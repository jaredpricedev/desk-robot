/**
 * Rocky's eyes, for every screen: the robot's 128x64 OLED, the dashboard, the magic mirror.
 *
 * Everything is designed on the robot's own 128x64 pixel grid and drawn from signed distance fields (SDFs): an eye, a
 * heart, a letter is a function that says how far a point is from its edge. The same functions draw:
 *   - a 1-bit 128x64 frame, pixel for pixel what firmware/src/eye_tricks.cpp draws on the OLED (pixel mode), and
 *   - a smooth, anti-aliased, glowing frame at any size (smooth mode), for big screens.
 * Because shapes are distance fields, eyes can do things real eyes can't: melt into letters, morph into objects
 * (two SDFs blended), ooze together into one eye and split again (smooth union), cast a dark "halo" when one passes
 * in front of the other, roll, stack, drip...
 *
 * The normal face (12 emotions from a face pack, blinks, glances, darting pupils, flourishes, sleep) follows
 * firmware/src/face.cpp. Tricks follow firmware/src/eye_tricks.cpp. Change one, change the other.
 *
 *   const face = new CompanionFace(canvas, { theme: "mirror", pixel: false });
 *   face.start();
 *   face.setEmotion("happy");
 *   face.play("spell", "HELLO");   // see COMPANION_TRICKS for the list
 */
(function (global) {
  "use strict";

  const W = 128;
  const H = 64;

  const EMOTIONS = ["neutral", "happy", "sad", "angry", "surprised", "sleepy", "thinking",
    "curious", "skeptical", "excited", "love", "confused"];

  // ── font ─────────────────────────────────────────────────────────────────────────────────────────────────────────

  // 5x7 glyphs, ASCII 32..95; 7 row bytes each, bit 4 = leftmost. '@' is a heart. Same table as eye_tricks.cpp.
  const FONT = [
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  // ' '
    0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04,  // '!'
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // '"' (unused)
    0x0a, 0x0a, 0x1f, 0x0a, 0x1f, 0x0a, 0x0a,  // '#'
    0x04, 0x0f, 0x14, 0x0e, 0x05, 0x1e, 0x04,  // '$'
    0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03,  // '%'
    0x0c, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0d,  // '&'
    0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00,  // "'"
    0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02,  // '('
    0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08,  // ')'
    0x00, 0x15, 0x0e, 0x1f, 0x0e, 0x15, 0x00,  // '*'
    0x00, 0x04, 0x04, 0x1f, 0x04, 0x04, 0x00,  // '+'
    0x00, 0x00, 0x00, 0x00, 0x0c, 0x04, 0x08,  // ','
    0x00, 0x00, 0x00, 0x1f, 0x00, 0x00, 0x00,  // '-'
    0x00, 0x00, 0x00, 0x00, 0x00, 0x0c, 0x0c,  // '.'
    0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x00,  // '/'
    0x0e, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0e,  // '0'
    0x04, 0x0c, 0x04, 0x04, 0x04, 0x04, 0x0e,  // '1'
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1f,  // '2'
    0x1f, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0e,  // '3'
    0x02, 0x06, 0x0a, 0x12, 0x1f, 0x02, 0x02,  // '4'
    0x1f, 0x10, 0x1e, 0x01, 0x01, 0x11, 0x0e,  // '5'
    0x06, 0x08, 0x10, 0x1e, 0x11, 0x11, 0x0e,  // '6'
    0x1f, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08,  // '7'
    0x0e, 0x11, 0x11, 0x0e, 0x11, 0x11, 0x0e,  // '8'
    0x0e, 0x11, 0x11, 0x0f, 0x01, 0x02, 0x0c,  // '9'
    0x00, 0x0c, 0x0c, 0x00, 0x0c, 0x0c, 0x00,  // ':'
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // ';' (unused)
    0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02,  // '<'
    0x00, 0x00, 0x1f, 0x00, 0x1f, 0x00, 0x00,  // '='
    0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08,  // '>'
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // '?'
    0x00, 0x0a, 0x1f, 0x1f, 0x0e, 0x04, 0x00,  // '@'
    0x0e, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11,  // 'A'
    0x1e, 0x11, 0x11, 0x1e, 0x11, 0x11, 0x1e,  // 'B'
    0x0e, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0e,  // 'C'
    0x1e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1e,  // 'D'
    0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x1f,  // 'E'
    0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x10,  // 'F'
    0x0e, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0f,  // 'G'
    0x11, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11,  // 'H'
    0x0e, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0e,  // 'I'
    0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0c,  // 'J'
    0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11,  // 'K'
    0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1f,  // 'L'
    0x11, 0x1b, 0x15, 0x15, 0x11, 0x11, 0x11,  // 'M'
    0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11,  // 'N'
    0x0e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e,  // 'O'
    0x1e, 0x11, 0x11, 0x1e, 0x10, 0x10, 0x10,  // 'P'
    0x0e, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0d,  // 'Q'
    0x1e, 0x11, 0x11, 0x1e, 0x14, 0x12, 0x11,  // 'R'
    0x0f, 0x10, 0x10, 0x0e, 0x01, 0x01, 0x1e,  // 'S'
    0x1f, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04,  // 'T'
    0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e,  // 'U'
    0x11, 0x11, 0x11, 0x11, 0x11, 0x0a, 0x04,  // 'V'
    0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0a,  // 'W'
    0x11, 0x11, 0x0a, 0x04, 0x0a, 0x11, 0x11,  // 'X'
    0x11, 0x11, 0x0a, 0x04, 0x04, 0x04, 0x04,  // 'Y'
    0x1f, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1f,  // 'Z'
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // '[' (unused)
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // '\\' (unused)
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // ']' (unused)
    0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04,  // '^' (unused)
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1f,  // '_'
  ];

  // Small pictures from face.cpp, a row per string ('#' = lit).
  const BANG = ["###", "###", "###", "###", "###", "###", "###", "...", "###", "###"];
  const QUESTION = [".#####.", "##...##", "##...##", ".....##", "....##.", "...##..",
    "..##...", "..##...", ".......", "..##...", "..##..."];
  const HEART = [".##.##.", "#######", "#######", ".#####.", "..###..", "...#..."];

  // ── math ─────────────────────────────────────────────────────────────────────────────────────────────────────────

  const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
  const sat = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
  const lerp = (a, b, t) => a + (b - a) * t;
  const smooth = (t) => { t = sat(t); return t * t * (3 - 2 * t); };
  const easeIn = (t) => { t = sat(t); return t * t * t; };
  const easeOut = (t) => { t = sat(t); return 1 - (1 - t) * (1 - t) * (1 - t); };
  const easeInOut = (t) => { t = sat(t); return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; };
  const easeOutBack = (t) => { t = sat(t); const u = t - 1; return 1 + 2.70158 * u * u * u + 1.70158 * u * u; };
  const bump = (t) => (t <= 0 || t >= 1 ? 0 : Math.sin(Math.PI * t));
  const sgn = (v) => (v > 0 ? 1 : v < 0 ? -1 : 0);
  // A triangle wave between -1 and 1, 0 at x = 0, period 1.
  const tri = (x) => { const f = x + 0.25 - Math.floor(x + 0.25); return 1 - 4 * Math.abs(f - 0.5); };
  // Integer hash -> 0..1. Exactly the same in eye_tricks.cpp (uint32 arithmetic).
  function hash(n) {
    n = n | 0;
    n = Math.imul(n ^ (n >>> 16), 0x7feb352d);
    n = Math.imul(n ^ (n >>> 15), 0x846ca68b);
    n ^= n >>> 16;
    return (n >>> 0) / 4294967296;
  }
  function noise(x, seed) {
    const i = Math.floor(x);
    const f = x - i;
    return lerp(hash(i * 131 + seed), hash((i + 1) * 131 + seed), f * f * (3 - 2 * f));
  }

  // ── distance fields (logical pixels, y down; < 0 inside) ─────────────────────────────────────────────────────────

  function sdBox(px, py, hw, hh, r) {
    r = Math.min(r, hw, hh);
    const qx = Math.abs(px) - hw + r;
    const qy = Math.abs(py) - hh + r;
    const ox = qx > 0 ? qx : 0;
    const oy = qy > 0 ? qy : 0;
    return Math.sqrt(ox * ox + oy * oy) + Math.min(Math.max(qx, qy), 0) - r;
  }
  function sdCircle(px, py, r) { return Math.sqrt(px * px + py * py) - r; }
  function sdSeg(px, py, ax, ay, bx, by, r) {
    const pax = px - ax, pay = py - ay, bax = bx - ax, bay = by - ay;
    const h = sat((pax * bax + pay * bay) / (bax * bax + bay * bay || 1));
    const dx = pax - bax * h, dy = pay - bay * h;
    return Math.sqrt(dx * dx + dy * dy) - r;
  }
  function smin(a, b, k) {
    if (k <= 0) return a < b ? a : b;
    const h = Math.max(k - Math.abs(a - b), 0) / k;
    return Math.min(a, b) - h * h * k * 0.25;
  }
  function sdPoly(px, py, v) {
    const n = v.length / 2;
    let d = (px - v[0]) * (px - v[0]) + (py - v[1]) * (py - v[1]);
    let s = 1;
    for (let i = 0, j = n - 1; i < n; j = i, i++) {
      const ex = v[j * 2] - v[i * 2], ey = v[j * 2 + 1] - v[i * 2 + 1];
      const wx = px - v[i * 2], wy = py - v[i * 2 + 1];
      const h = sat((wx * ex + wy * ey) / (ex * ex + ey * ey));
      const bx = wx - ex * h, by = wy - ey * h;
      d = Math.min(d, bx * bx + by * by);
      const c1 = py >= v[i * 2 + 1], c2 = py < v[j * 2 + 1], c3 = ex * wy > ey * wx;
      if ((c1 && c2 && c3) || (!c1 && !c2 && !c3)) s = -s;
    }
    return s * Math.sqrt(d);
  }
  // Heart, y up, tip at the origin, ~1.1 tall.
  function sdHeartUp(x, y) {
    x = Math.abs(x);
    if (y + x > 1) return Math.sqrt((x - 0.25) * (x - 0.25) + (y - 0.75) * (y - 0.75)) - Math.SQRT2 / 4;
    const a = x * x + (y - 1) * (y - 1);
    const m = 0.5 * Math.max(x + y, 0);
    const b = (x - m) * (x - m) + (y - m) * (y - m);
    return Math.sqrt(Math.min(a, b)) * sgn(x - y);
  }
  // Five-point star, y up, outer radius r, inner ratio rf.
  function sdStar5(px, py, r, rf) {
    const k1x = 0.809016994375, k1y = -0.587785252292;
    px = Math.abs(px);
    let t = Math.max(k1x * px + k1y * py, 0);
    px -= 2 * t * k1x; py -= 2 * t * k1y;
    t = Math.max(-k1x * px + k1y * py, 0);
    px -= 2 * t * -k1x; py -= 2 * t * k1y;
    px = Math.abs(px);
    py -= r;
    const bax = -rf * k1y, bay = rf * k1x - 1;
    const h = clamp((px * bax + py * bay) / (bax * bax + bay * bay), 0, r);
    const dx = px - bax * h, dy = py - bay * h;
    return Math.sqrt(dx * dx + dy * dy) * sgn(py * bax - px * bay);
  }

  // One eye, centred on 0,0, exactly as face.cpp's inEye decides which pixels are lit (d <= 0 there).
  // e: w h rt rb st sb lid cheek inner (+1 = the inner edge is to the right: the left eye), outline, wave, wavePh
  function sdEye(x, y, e) {
    const hw = e.w * 0.5, hh = e.h * 0.5;
    const u = clamp(x / hw * e.inner, -1, 1);
    const topCut = e.st >= 0 ? e.st * (u + 1) * 0.5 : -e.st * (1 - u) * 0.5;
    const botCut = e.sb >= 0 ? e.sb * (u + 1) * 0.5 : -e.sb * (1 - u) * 0.5;
    const yy = y - topCut * (hh - y) / e.h + botCut * (y + hh) / e.h;
    let d = sdBox(x, yy, hw, hh, yy < 0 ? e.rt : e.rb);
    if (e.lid > 0) d = Math.max(d, -hh + e.lid - yy);
    if (e.cheek > 0.5) {
      const ccy = hh + e.w - e.cheek;
      d = Math.max(d, e.w - Math.sqrt(x * x + (y - ccy) * (y - ccy)));
    }
    if (e.wave) d = Math.max(d, -hh + e.wave * (1 + Math.sin(x * 0.42 + e.wavePh)) - y);  // a dripping top edge
    if (e.outline) d = Math.max(d, -d - 2);
    return d;
  }

  // ── objects the eyes can turn into (unit size: about -1..1, y down) ──────────────────────────────────────────────

  const ICONS = ["heart", "star", "spiral", "x", "check", "bulb", "note", "sun", "moon", "bolt", "gear", "target",
    "cloud", "drop"];
  const BOLT = [0.18, -1.0, -0.55, 0.12, -0.08, 0.12, -0.25, 1.0, 0.55, -0.2, 0.08, -0.2];
  const DROP = [0, -1.0, 0.47, 0.1, -0.47, 0.1];

  // t: seconds (animation), side: +1 / -1 (so a pair can turn opposite ways)
  function sdIcon(id, u, v, t, side) {
    switch (id) {
      case 0: {  // heart: beats (two thumps a second)
        const ph = t - Math.floor(t);
        const beat = 1 + 0.13 * Math.max(bump(ph / 0.16), 0.7 * bump((ph - 0.22) / 0.16));
        return sdHeartUp(u / beat * 0.62, 0.53 - v / beat * 0.62) / 0.62 * beat;
      }
      case 1: {  // star: rocks and twinkles
        const a = Math.sin(t * 2.4) * 0.28 * side, c = Math.cos(a), s = Math.sin(a);
        const x = c * u + s * v, y = -s * u + c * v;
        return sdStar5(x, -y + 0.05, 1.02, 0.46);
      }
      case 2: {  // spiral: spins (hypnotised)
        const r = Math.sqrt(u * u + v * v);
        const turns = 2.25, a = 1 / (2 * Math.PI * turns);
        let spin = (t * 7 * side) % (2 * Math.PI);
        if (spin > 0) spin -= 2 * Math.PI;   // kept in (-2pi, 0] so the arms never run out
        const th = Math.atan2(v, u) + spin;
        const n = Math.max(0, Math.round((r / a - th) / (2 * Math.PI)));
        const d = Math.abs(r - a * (th + 2 * Math.PI * n)) - a * Math.PI * 0.46;
        return Math.max(d, r - 1);
      }
      case 3:  // x: knocked out
        return Math.min(sdSeg(u, v, -0.62, -0.62, 0.62, 0.62, 0.21), sdSeg(u, v, -0.62, 0.62, 0.62, -0.62, 0.21));
      case 4:  // check
        return Math.min(sdSeg(u, v, -0.68, 0.0, -0.22, 0.46, 0.2), sdSeg(u, v, -0.22, 0.46, 0.7, -0.52, 0.2));
      case 5: {  // bulb: an idea, rays flashing
        const glass = sdCircle(u, v + 0.24, 0.6);
        const base = sdBox(u, v - 0.6, 0.3, 0.24, 0.08);
        let d = Math.max(smin(glass, base, 0.2), -sdBox(u, v - 0.58, 0.5, 0.05, 0));
        if (t * 2.5 - Math.floor(t * 2.5) < 0.6) {
          for (let k = -2; k <= 2; k++) {
            const ang = -Math.PI / 2 + k * 0.62, ca = Math.cos(ang), sa = Math.sin(ang);
            d = Math.min(d, sdSeg(u, v + 0.24, ca * 0.86, sa * 0.86, ca * 1.12, sa * 1.12, 0.07));
          }
        }
        return d;
      }
      case 6: {  // note: bobs to a beat
        const vv = v + Math.sin(t * 6.5) * 0.1;
        const hx = u + 0.28, hy = vv - 0.52, c = Math.cos(0.4), s = Math.sin(0.4);
        const ex = (c * hx + s * hy) / 1.35, ey = -s * hx + c * hy;
        const head = sdCircle(ex, ey, 0.3) * 1.0;
        const stem = sdSeg(u, vv, 0.12, 0.46, 0.12, -0.86, 0.09);
        const flag = sdSeg(u, vv, 0.12, -0.86, 0.55, -0.42, 0.12);
        return Math.min(head, stem, flag);
      }
      case 7: {  // sun: rays turn
        const r = Math.sqrt(u * u + v * v), sec = Math.PI / 4;
        let a = Math.atan2(v, u) + t * 0.9 * side;
        a -= sec * Math.round(a / sec);
        return Math.min(r - 0.46, sdSeg(r * Math.cos(a), r * Math.sin(a), 0.66, 0, 0.98, 0, 0.1));
      }
      case 8: {  // moon: rocks
        const a = Math.sin(t * 1.6) * 0.16, c = Math.cos(a), s = Math.sin(a);
        const x = c * u + s * v, y = -s * u + c * v;
        return Math.max(sdCircle(x, y, 0.86), -sdCircle(x - 0.42, y + 0.24, 0.7));
      }
      case 9: {  // bolt: flickers
        const f = hash(Math.floor(t * 14)) < 0.12 ? 0.86 : 1;
        return sdPoly(u / f, v / f, BOLT) * f;
      }
      case 10: {  // gear: a pair meshes (they turn opposite ways)
        const r = Math.sqrt(u * u + v * v), a = Math.atan2(v, u) + t * 1.8 * side;
        const R = 0.74 + 0.2 * clamp(Math.cos(8 * a) * 2.4, -1, 1);
        return Math.max((r - R) * 0.8, 0.3 - r);
      }
      case 11: {  // target: locks on (pulses)
        const k = 1 + 0.07 * Math.sin(t * 7);
        const x = u / k, y = v / k, r = Math.sqrt(x * x + y * y);
        let d = Math.min(Math.abs(r - 0.7) - 0.1, r - 0.18);
        d = Math.min(d, sdSeg(x, y, 0, -1.04, 0, -0.42, 0.08), sdSeg(x, y, 0, 0.42, 0, 1.04, 0.08));
        d = Math.min(d, sdSeg(x, y, -1.04, 0, -0.42, 0, 0.08), sdSeg(x, y, 0.42, 0, 1.04, 0, 0.08));
        return d * k;
      }
      case 12: {  // cloud: drifts
        const x = u + Math.sin(t * 1.4) * 0.07;
        let d = sdCircle(x + 0.42, v - 0.1, 0.42);
        d = smin(d, sdCircle(x - 0.05, v + 0.14, 0.55), 0.12);
        d = smin(d, sdCircle(x - 0.5, v - 0.12, 0.38), 0.12);
        return smin(d, sdBox(x, v - 0.3, 0.86, 0.24, 0.24), 0.1);
      }
      case 13: {  // drop: wobbles
        const k = 1 + Math.sin(t * 5) * 0.05;
        const x = u * k, y = v / k;
        return smin(sdCircle(x, y - 0.32, 0.56), sdPoly(x, y, DROP), 0.1);
      }
      default:
        return sdCircle(u, v, 0.8);
    }
  }

  // ── dot-matrix sprites (text and the little pictures) ────────────────────────────────────────────────────────────

  let DOT_FILL = 1;   // < 1 shows the gaps between dots (smooth mode); 1 = solid pixels (the OLED)

  function makeSprite(rows) {
    const h = rows.length, w = rows[0].length, bits = new Uint8Array(w * h);
    for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) bits[j * w + i] = rows[j][i] === "#" ? 1 : 0;
    return { w, h, bits };
  }
  // Text -> a sprite: 5x7 glyphs, one empty column between them. Lowercase is shown uppercase; ♥ is '@'.
  function textSprite(text) {
    const codes = [];
    for (const ch of String(text || "").replace(/♥|❤/g, "@").toUpperCase()) {
      const c = ch.charCodeAt(0);
      codes.push(c >= 32 && c < 96 ? c - 32 : 31);   // anything else shows as '?'
      if (codes.length >= 40) break;
    }
    if (!codes.length) codes.push(0);
    const w = codes.length * 6 - 1, h = 7, bits = new Uint8Array(w * h);
    codes.forEach((g, n) => {
      for (let j = 0; j < 7; j++) {
        const row = FONT[g * 7 + j];
        for (let i = 0; i < 5; i++) if (row & (0x10 >> i)) bits[j * w + n * 6 + i] = 1;
      }
    });
    return { w, h, bits, n: codes.length };
  }
  const SPR_BANG = makeSprite(BANG);
  const SPR_QUESTION = makeSprite(QUESTION);
  const SPR_HEART = makeSprite(HEART);

  // Distance to a sprite drawn with s-pixel cells, centred on 0,0. wave: letters bob (amplitude, per 6-cell char).
  function sdSprite(x, y, sp, s, wave, t) {
    const hw = sp.w * s * 0.5, hh = sp.h * s * 0.5;
    const ox = Math.abs(x) - hw, oy = Math.abs(y) - hh - (wave || 0);
    if (ox > s || oy > s) return Math.sqrt(Math.max(ox, 0) ** 2 + Math.max(oy, 0) ** 2);
    const half = s * 0.5 * DOT_FILL, rr = s * 0.36;
    const fu = Math.floor((x + hw) / s);
    let d = 1e9;
    for (let i = fu - 1; i <= fu + 1; i++) {
      if (i < 0 || i >= sp.w) continue;
      const shift = wave ? Math.round(wave * Math.sin(t * 5 + Math.floor(i / 6) * 0.9)) : 0;
      const fv = Math.floor((y - shift + hh) / s);
      for (let j = fv - 1; j <= fv + 1; j++) {
        if (j < 0 || j >= sp.h || !sp.bits[j * sp.w + i]) continue;
        d = Math.min(d, sdBox(x - ((i + 0.5) * s - hw), y - shift - ((j + 0.5) * s - hh), half, half, rr));
      }
    }
    return d < 1e9 ? d : s * 0.9;
  }

  // ── scenes ───────────────────────────────────────────────────────────────────────────────────────────────────────
  //
  // A frame is a list of groups painted in order. A group is a union of items (smooth union with k > 0, so shapes
  // ooze together); "cut" groups paint black (pupils, the halo of an eye passing in front of the other). An item is a
  // primitive p, or p morphing into q (mix 0..1; sweep makes the morph travel left to right across the screen).

  const P_EYE = 1, P_CIRCLE = 2, P_BOX = 3, P_RING = 4, P_SEG = 5, P_ICON = 6, P_SPRITE = 7, P_BARS = 8;

  function prim(k, o) {
    const p = { k, x: 0, y: 0, rot: 0, sx: 1, sy: 1, ox: 0, oy: 0, grow: 0, ex: 1, ey: 1, pad: 1, mx: NaN, my: NaN, md: 0 };
    Object.assign(p, o);
    p.c = Math.cos(p.rot);
    p.s = Math.sin(p.rot);
    switch (k) {  // local half extents (around ox, oy) for the bounding box
      case P_EYE: p.ex = p.e.w * 0.5 + 1; p.ey = p.e.h * 0.5 + 1; break;
      case P_CIRCLE: p.ex = p.ey = p.r; break;
      case P_BOX: case P_RING: p.ex = p.hw + (p.t || 0); p.ey = p.hh + (p.t || 0); break;
      case P_SEG: p.ex = Math.max(Math.abs(p.ax), Math.abs(p.bx)) + p.r; p.ey = Math.max(Math.abs(p.ay), Math.abs(p.by)) + p.r; break;
      case P_ICON: p.ex = p.ey = p.R * 1.25; break;
      case P_SPRITE: p.ex = p.sp.w * p.ss * 0.5 + 1; p.ey = p.sp.h * p.ss * 0.5 + 1 + (p.wave || 0); break;
      case P_BARS: p.ex = p.n * p.gap * 0.5 + p.hw; p.ey = Math.max(...p.hs) + 1; break;
      default: break;
    }
    const m = Math.max(p.sx, p.sy);
    if (p.rot) {
      const cx = p.ox * p.sx, cy = p.oy * p.sy;
      const rad = Math.sqrt(cx * cx + cy * cy) + Math.sqrt(p.ex * p.ex + p.ey * p.ey) * m + p.grow + 1;
      p.b = [p.x - rad, p.y - rad, p.x + rad, p.y + rad];
    } else {
      p.b = [p.x + (p.ox - p.ex) * p.sx - p.grow - 1, p.y + (p.oy - p.ey) * p.sy - p.grow - 1,
        p.x + (p.ox + p.ex) * p.sx + p.grow + 1, p.y + (p.oy + p.ey) * p.sy + p.grow + 1];
    }
    return p;
  }

  // Each primitive remembers its last answer: several items can share one (two eyes melting into the same word).
  function evalPrim(p, x, y) {
    if (x === p.mx && y === p.my) return p.md;
    p.mx = x; p.my = y;
    return (p.md = evalPrimNow(p, x, y));
  }
  function evalPrimNow(p, x, y) {
    // Outside its box: the distance to the box, plus the margin the box keeps around the shape (cheap, and never
    // so small that a smooth union would light pixels out there).
    const b = p.b;
    if (x < b[0] || x > b[2] || y < b[1] || y > b[3]) {
      const dx = Math.max(b[0] - x, 0, x - b[2]), dy = Math.max(b[1] - y, 0, y - b[3]);
      return Math.sqrt(dx * dx + dy * dy) + p.pad;
    }
    let dx = x - p.x, dy = y - p.y;
    if (p.rot) { const rx = p.c * dx + p.s * dy; dy = -p.s * dx + p.c * dy; dx = rx; }
    const lx = dx / p.sx - p.ox, ly = dy / p.sy - p.oy;
    let d;
    switch (p.k) {
      case P_EYE: d = sdEye(lx, ly, p.e); break;
      case P_CIRCLE: d = sdCircle(lx, ly, p.r); break;
      case P_BOX: d = sdBox(lx, ly, p.hw, p.hh, p.r); break;
      case P_RING: d = Math.abs(sdBox(lx, ly, p.hw, p.hh, p.r)) - p.t; break;
      case P_SEG: d = sdSeg(lx, ly, p.ax, p.ay, p.bx, p.by, p.r); break;
      case P_ICON: d = sdIcon(p.id, lx / p.R, ly / p.R, p.t, p.side || 1) * p.R; break;
      case P_SPRITE: d = sdSprite(lx, ly, p.sp, p.ss, p.wave, p.t); break;
      case P_BARS: {
        d = 1e9;
        for (let i = 0; i < p.n; i++) d = Math.min(d, sdBox(lx - (i - (p.n - 1) / 2) * p.gap, ly, p.hw, p.hs[i], p.hw));
        break;
      }
      default: d = 1e9;
    }
    return d * Math.min(p.sx, p.sy) - p.grow;
  }

  function item(p, q, mix, sweep) { return { p, q: q || null, mix: q ? sat(mix) : 0, sweep: sweep || 0 }; }

  function evalItem(it, x, y) {
    if (!it.q || (it.mix <= 0 && !it.sweep)) return evalPrim(it.p, x, y);
    let m = it.mix;
    if (it.sweep) m = sat(m * (1 + it.sweep) - it.sweep * (x / W));
    if (m <= 0) return evalPrim(it.p, x, y);
    if (m >= 1) return evalPrim(it.q, x, y);
    return lerp(evalPrim(it.p, x, y), evalPrim(it.q, x, y), m);
  }

  function itemBox(it) {
    const b = it.p.b.slice();
    if (it.q && (it.mix > 0 || it.sweep)) {
      b[0] = Math.min(b[0], it.q.b[0]); b[1] = Math.min(b[1], it.q.b[1]);
      b[2] = Math.max(b[2], it.q.b[2]); b[3] = Math.max(b[3], it.q.b[3]);
    }
    return b;
  }

  class Scene {
    constructor() { this.groups = []; this.glitch = 0; this.step = 0; }
    paint(items, k) { return this.add(false, items, k); }
    cut(items, k) { return this.add(true, items, k); }
    add(cut, items, k) {
      if (!items.length) return this;
      k = k || 0;
      // A smooth union reaches k/2 beyond each shape: widen their boxes so it isn't clipped there.
      if (k > 0) for (const it of items) for (const p of [it.p, it.q]) if (p) { p.b[0] -= k; p.b[1] -= k; p.b[2] += k; p.b[3] += k; p.pad += k; }
      this.groups.push({ cut, k, items });
      return this;
    }
  }

  // The glitch trick: rows slide sideways in bands of 3.
  function glitchShift(sc, y) {
    if (!sc.glitch) return 0;
    const band = Math.floor(y / 3);
    if (hash(band * 13 + sc.step * 101) > 0.42 * sc.glitch) return 0;
    return Math.round((hash(band * 31 + sc.step * 7) - 0.5) * 22 * sc.glitch);
  }

  // Paints a scene into A (coverage 0..1), k raster pixels per logical pixel. pixel = hard 1-bit edges (the OLED).
  function rasterize(sc, A, k, pixel) {
    const RW = W * k, RH = H * k, inv = 1 / k;
    for (const g of sc.groups) {
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const it of g.items) {
        const b = itemBox(it);
        x0 = Math.min(x0, b[0]); y0 = Math.min(y0, b[1]); x1 = Math.max(x1, b[2]); y1 = Math.max(y1, b[3]);
      }
      const pad = g.k + 1 + (sc.glitch ? 12 : 0);
      const rx0 = clamp(Math.floor((x0 - pad) * k), 0, RW), rx1 = clamp(Math.ceil((x1 + pad) * k), 0, RW);
      const ry0 = clamp(Math.floor((y0 - pad) * k), 0, RH), ry1 = clamp(Math.ceil((y1 + pad) * k), 0, RH);
      const items = g.items, n = items.length;
      for (let ry = ry0; ry < ry1; ry++) {
        const y = (ry + 0.5) * inv;
        const shift = glitchShift(sc, Math.floor(y));
        const row = ry * RW;
        for (let rx = rx0; rx < rx1; rx++) {
          const x = (rx + 0.5) * inv - shift;
          let d = evalItem(items[0], x, y);
          for (let i = 1; i < n; i++) d = smin(d, evalItem(items[i], x, y), g.k);
          const c = pixel ? (d <= 0 ? 1 : 0) : sat(0.5 - d * k);
          if (c <= 0) continue;
          const idx = row + rx;
          A[idx] = g.cut ? A[idx] * (1 - c) : A[idx] + (1 - A[idx]) * c;
        }
      }
    }
    if (sc.glitch) {   // static
      for (let y = 0; y < H; y++) {
        for (let x = 0; x < W; x++) {
          if (hash(x * 131 + y * 977 + sc.step * 7919) >= 0.02 * sc.glitch * sc.glitch) continue;
          for (let j = 0; j < k; j++) for (let i = 0; i < k; i++) A[(y * k + j) * RW + x * k + i] = 1;
        }
      }
    }
  }

  // ── face packs (server/faces/*.json) ─────────────────────────────────────────────────────────────────────────────

  const ROCKY_PACK = {"name": "Default", "gap": 16, "y": 0, "cyclops": false, "outline": false, "glint": true, "mouth": "never", "asleep": {"w": 30, "h": 3, "rt": 1, "rb": 1}, "emotions": {
    "neutral": {"w": 34, "h": 34, "rt": 12, "rb": 12, "variants": [{"w": 32, "h": 32, "rt": 16, "rb": 16}, {"w": 36, "h": 30, "rt": 11, "rb": 11, "lid": 3}]},
    "happy": {"w": 36, "h": 36, "rt": 12, "rb": 12, "cheek": 16, "fx": ["blush"], "variants": [{"w": 38, "h": 34, "rt": 16, "rb": 12, "cheek": 24}, {"w": 36, "h": 38, "rt": 15, "rb": 15, "cheek": 8, "gaze": [0, -2]}]},
    "sad": {"w": 32, "h": 26, "rt": 10, "rb": 10, "st": -9, "lid": 4, "fx": ["tear"], "variants": [{"w": 30, "h": 22, "rt": 9, "rb": 9, "st": -12, "lid": 6, "dy": 3, "gaze": [0, 4]}, {"w": 36, "h": 36, "rt": 14, "rb": 16, "st": -12, "lid": 2, "gaze": [0, 3]}]},
    "angry": {"w": 34, "h": 24, "rt": 8, "rb": 8, "st": 10, "fx": ["steam", "shake"], "variants": [{"w": 36, "h": 18, "rt": 6, "rb": 6, "st": 12, "fx": ["steam"]}, {"w": 32, "h": 26, "rt": 8, "rb": 10, "st": 14, "cheek": 6, "fx": ["shake"]}]},
    "surprised": {"w": 38, "h": 44, "rt": 19, "rb": 19, "fx": ["pop"], "pop": 0.3, "variants": [{"w": 30, "h": 48, "rt": 15, "rb": 15}, {"w": 34, "h": 40, "rt": 17, "rb": 17, "right": {"w": 40, "h": 48, "rt": 20, "rb": 20, "dy": -2}}]},
    "sleepy": {"w": 34, "h": 26, "rt": 10, "rb": 10, "lid": 14, "variants": [{"w": 34, "h": 24, "rt": 10, "rb": 10, "lid": 16, "dy": 3, "gaze": [0, 3]}, {"w": 34, "h": 26, "rt": 10, "rb": 10, "lid": 11, "right": {"lid": 18}}]},
    "thinking": {"w": 30, "h": 30, "rt": 11, "rb": 11, "lid": 5, "fx": ["dots"], "gaze": [7, -5], "variants": [{"right": {"lid": 9}, "gaze": [-7, -5]}, {"w": 34, "h": 20, "rt": 8, "rb": 8, "st": 4, "lid": 0, "gaze": [0, -2]}]},
    "curious": {"w": 30, "h": 30, "rt": 11, "rb": 11, "right": {"w": 38, "h": 40, "rt": 15, "rb": 15, "dy": -2}, "gaze": [-5, -3], "pop": 0.15, "variants": [{"w": 38, "h": 40, "rt": 15, "rb": 15, "dy": -2, "right": {"w": 30, "h": 30, "rt": 11, "rb": 11, "dy": 0}, "gaze": [5, -3]}, {"w": 36, "h": 40, "rt": 16, "rb": 16, "right": {}, "gaze": [0, -4], "pop": 0.2}]},
    "skeptical": {"w": 34, "h": 38, "rt": 13, "rb": 12, "st": -3, "right": {"w": 34, "h": 34, "rt": 12, "rb": 12, "lid": 17}, "gaze": [4, 0], "variants": [{"w": 34, "h": 34, "rt": 12, "rb": 12, "st": 0, "lid": 17, "right": {"w": 34, "h": 38, "rt": 13, "rb": 12, "st": -3, "lid": 0}, "gaze": [-4, 0]}, {"w": 36, "h": 20, "rt": 7, "rb": 7, "st": 0, "right": {}, "gaze": [6, 0]}]},
    "excited": {"w": 38, "h": 40, "rt": 16, "rb": 16, "cheek": 10, "fx": ["sparkle", "bounce"], "pop": 0.25, "variants": [{"w": 40, "h": 44, "rt": 20, "rb": 20, "cheek": 0}, {"w": 38, "h": 36, "rt": 16, "rb": 12, "cheek": 20}]},
    "love": {"w": 36, "h": 34, "rt": 14, "rb": 14, "cheek": 12, "fx": ["hearts", "blush"], "pop": 0.2, "variants": [{"w": 36, "h": 30, "rt": 13, "rb": 13, "lid": 8, "cheek": 8, "gaze": [0, -3]}, {"w": 40, "h": 36, "rt": 18, "rb": 12, "cheek": 20, "fx": ["hearts"], "gaze": [0, -3]}]},
    "confused": {"w": 32, "h": 36, "rt": 13, "rb": 12, "st": -5, "right": {"w": 28, "h": 24, "rt": 10, "rb": 10, "st": 4, "dy": 4}, "fx": ["question", "wobble"], "variants": [{"w": 28, "h": 24, "rt": 10, "rb": 10, "st": 4, "dy": 4, "right": {"w": 32, "h": 36, "rt": 13, "rb": 12, "st": -5, "dy": 0}}, {"w": 32, "h": 30, "rt": 12, "rb": 12, "st": 6, "dy": -2, "right": {"h": 26, "st": -6, "dy": 3}, "fx": ["question"]}]}
  }};   // server/faces/rocky.json (test_faces.py checks they match)
  const MAX_VARIANTS = 3;   // looks besides the main one (face.h kMaxLooks - 1)
  const EYE_KEYS = { w: [34, 4, 120], h: [34, 2, 64], rt: [12, 0, 32], rb: [12, 0, 32], st: [0, -30, 30], sb: [0, -30, 30],
    lid: [0, 0, 40], cheek: [0, 0, 40], dx: [0, -30, 30], dy: [0, -30, 30] };

  function readEye(o, base) {
    const e = Object.assign({}, base);
    if (!o) return e;
    for (const key in EYE_KEYS) if (typeof o[key] === "number") e[key] = clamp(o[key], EYE_KEYS[key][1], EYE_KEYS[key][2]);
    return e;
  }
  const plainEye = () => readEye(null, { w: 34, h: 34, rt: 12, rb: 12, st: 0, sb: 0, lid: 0, cheek: 0, dx: 0, dy: 0 });

  // One of an emotion's looks (face.cpp readLook): its main one (v null), or a variant, which lists only what it
  // changes ("right" and "fx" whole).
  function readLook(e, v) {
    const pick = (k) => (v && v[k] != null ? v[k] : e[k]);
    const l = readEye(v, readEye(e, plainEye()));
    const gaze = pick("gaze") || [0, 0];
    return {
      l, r: readEye(pick("right"), l), pop: clamp(pick("pop") ?? 0.12, 0, 0.6), smile: clamp(pick("smile") ?? 0, -6, 6),
      gx: clamp(gaze[0] ?? 0, -20, 20), gy: clamp(gaze[1] ?? 0, -20, 20), fx: pick("fx") || [],
    };
  }

  // As face.cpp applyPackJson: anything left out stays as Rocky's; a listed emotion starts from the plain eye. Each
  // emotion has a list of looks: its main one, then its variants.
  function parsePack(json, base) {
    const p = {
      name: json.name || "unnamed", gap: clamp(json.gap ?? 16, 0, 60), y: clamp(json.y ?? 0, -20, 20),
      cyclops: !!json.cyclops, outline: !!json.outline, glint: json.glint !== false,
      mouth: ["talk", "always", "never"].includes(json.mouth) ? json.mouth : "talk",
      asleep: readEye(json.asleep, base ? base.asleep : plainEye()), looks: {},
    };
    for (const name of EMOTIONS) {
      const e = (json.emotions || {})[name];
      if (!e) { p.looks[name] = base ? base.looks[name] : [{ l: plainEye(), r: plainEye(), gx: 0, gy: 0, pop: 0.12, smile: 0, fx: [] }]; continue; }
      p.looks[name] = [readLook(e, null)].concat((Array.isArray(e.variants) ? e.variants : []).slice(0, MAX_VARIANTS).map((v) => readLook(e, v)));
    }
    return p;
  }
  const DEFAULT_PACK = parsePack(ROCKY_PACK, null);

  // ── the tricks ───────────────────────────────────────────────────────────────────────────────────────────────────
  //
  // Each trick builds a frame from the time since it started (T, s), its length (D, s) and "home": where the eyes
  // are right now, with their live shapes, blinks and pupils. intro/outro: the morph in and out of a held trick;
  // hold: how long it holds by default (ms overrides it; ms < 0 = until stop()).

  function eyeT(E, t) {
    // An eye, moved: t = {x, y, rot, sx, sy, e (shape override), look: [x, y] pupils -1..1, ps (pupil size 0..1)}
    t = t || {};
    return { E, x: t.x ?? E.cx, y: t.y ?? E.cy, rot: t.rot || 0, sx: t.sx ?? 1, sy: t.sy ?? 1, e: t.e || E.e,
      look: t.look || null, ps: t.ps ?? 1, icon: t.icon ?? -1, iconT: t.iconT || 0, side: t.side || E.e.inner };
  }
  const eyePrim = (m, grow) => prim(P_EYE, { x: m.x, y: m.y, rot: m.rot, sx: m.sx, sy: m.sy, e: m.e, grow: grow || 0 });

  function pupilOf(m) {
    const P = m.E.pupil;
    if (!P || m.ps <= 0.05) return null;
    let ox = P.ox, oy = P.oy;
    if (m.look) { ox = P.vx + clamp(m.look[0], -1, 1) * P.roomX; oy = P.vy + clamp(m.look[1], -1, 1) * P.roomY; }
    const base = { x: m.x, y: m.y, rot: m.rot, sx: m.sx, sy: m.sy, ox, oy };
    if (m.icon >= 0) {
      return { p: prim(P_ICON, Object.assign(base, { id: m.icon, R: (P.r + 1.6) * m.ps, t: m.iconT, side: m.side })), hl: null };
    }
    const p = prim(P_CIRCLE, Object.assign({}, base, { r: P.r * m.ps }));
    const hl = P.hl && m.ps > 0.9 && !m.look
      ? prim(P_BOX, Object.assign({}, base, { ox: P.hx, oy: P.hy, hw: 1, hh: 1, r: 0 })) : null;
    return { p, hl };
  }

  // Paints eyes with their pupils. o.k: smooth union (oozing). o.front: index of the eye in front: the other is
  // painted first, then a dark halo around the front one separates them (depth).
  function paintEyes(sc, ms, o) {
    o = o || {};
    const outline = ms.length && ms[0].E.outline;
    const layer = (list) => {
      sc.paint(list.map((m) => item(eyePrim(m))), o.k || 0);
      const pupils = list.map(pupilOf).filter(Boolean);
      if (outline) sc.paint(pupils.map((pp) => item(pp.p)));
      else {
        sc.cut(pupils.map((pp) => item(pp.p)));
        sc.paint(pupils.filter((pp) => pp.hl).map((pp) => item(pp.hl)));
      }
    };
    if (o.front == null || ms.length < 2) { layer(ms); return sc; }
    const front = ms[o.front], back = ms.filter((_, i) => i !== o.front);
    layer(back);
    sc.cut([item(eyePrim(front, 2.2))]);
    layer([front]);
    return sc;
  }

  const textPrim = (sp, cx, cy, s, extra) => {
    // Whole pixels when not scaled, so the OLED shows crisp letters.
    const x = Math.floor(cx - sp.w * s / 2) + sp.w * s / 2, y = Math.floor(cy - sp.h * s / 2) + sp.h * s / 2;
    return prim(P_SPRITE, Object.assign({ x, y, sp, ss: s }, extra || {}));
  };
  // The biggest cell size that fits n characters across the screen (and 7 rows down it).
  const textScale = (n) => Math.min(7, Math.floor(124 / (6 * n - 1)));

  const TRICKS = {
    // ── objects ──
    icon: {
      about: "Both eyes melt into objects: heart, star, spiral, x, check, bulb, note, sun, moon, bolt, gear, target, cloud, drop. Give two for a different one in each eye (\"sun moon\").",
      intro: 0.45, outro: 0.4, hold: 2.4,
      prep(arg) {
        const names = String(arg || "heart").toLowerCase().split(/[\s,]+/).filter(Boolean);
        const a = Math.max(0, ICONS.indexOf(names[0])), b = names[1] ? Math.max(0, ICONS.indexOf(names[1])) : a;
        return { a, b };
      },
      build(T, D, h, s) {
        const m = this.amount(T, D);
        const pop = T < this.intro ? easeOutBack(T / this.intro) : 1;
        const sc = new Scene();
        const ms = [eyeT(h.L, { ps: 1 - m * 2 }), eyeT(h.R, { ps: 1 - m * 2 })];
        if (m <= 0) return paintEyes(sc, ms);
        const items = ms.map((mm, i) => item(eyePrim(mm),
          prim(P_ICON, { x: mm.x, y: mm.y, id: i ? s.b : s.a, R: 15.5 * (0.6 + 0.4 * pop), t: T, side: i ? -1 : 1 }), m));
        sc.paint(items);
        if (m < 0.5) {
          const pupils = ms.map(pupilOf).filter(Boolean);
          sc.cut(pupils.map((pp) => item(pp.p)));
        }
        return sc;
      },
    },
    pupils: {
      about: "The eyes stay, the pupils turn into objects: hearts when smitten, stars when starstruck, spirals when dizzy...",
      intro: 0.3, outro: 0.3, hold: 2.6,
      prep(arg) { return { id: Math.max(0, ICONS.indexOf(String(arg || "heart").toLowerCase().trim())) }; },
      build(T, D, h, s) {
        const m = this.amount(T, D);
        const g = T < this.intro ? easeOutBack(T / this.intro) : 1 - easeIn((T - (D - this.outro)) / this.outro);
        const sc = new Scene();
        const ms = [h.L, h.R].map((E) => eyeT(E, m > 0 ? { icon: s.id, iconT: T, ps: Math.max(0.05, g) } : {}));
        return paintEyes(sc, ms);
      },
    },
    // ── words ──
    spell: {
      about: "The eyes melt into words, left to right, and the letters bob. Long text marquees through: the eyes zip off one side and come back in on the other.",
      intro: 0.6, outro: 0.5, hold: -1,
      prep(arg, ms) {
        const sp = textSprite(arg || "HI");
        const s = textScale(sp.n);
        if (s >= 2) return { sp, s, scroll: false, hold: Math.max(1.3, sp.n * 0.32) };
        const v = 46;   // px a second
        return { sp, s: 3, scroll: true, v, fixed: true, hold: (W + 8 + sp.w * 3) / v - 0.4 };
      },
      build(T, D, h, s) {
        const sc = new Scene();
        if (s.scroll) {
          // eyes look left and zip off; the text scrolls through; the eyes come back from the right
          const out = easeIn(T / 0.5), back = easeOutBack((T - (D - 0.6)) / 0.6);
          const dx = T < D - 0.6 ? -out * 120 : (1 - back) * 120;
          if (T < 0.5 || T > D - 0.6) {
            paintEyes(sc, [h.L, h.R].map((E) => eyeT(E, { x: E.cx + dx, sx: 1 + 0.25 * bump(T / 0.5), look: [T < 1 ? -1 : 1, 0] })));
          }
          const x = W + 4 + s.sp.w * s.s / 2 - s.v * (T - 0.3);
          sc.paint([item(textPrim(s.sp, x, 32, s.s))]);
          return sc;
        }
        const m = this.amount(T, D);
        const ms = [eyeT(h.L, { ps: 1 - m * 3 }), eyeT(h.R, { ps: 1 - m * 3 })];
        if (m <= 0) return paintEyes(sc, ms);
        const holding = T > this.intro && T < D - this.outro;
        const tp = textPrim(s.sp, 64, 32, s.s, { wave: holding && s.s <= 4 ? 1.4 : 0, t: T });
        const sweep = T < this.intro ? 0.7 : 0;
        sc.paint(ms.map((mm) => item(eyePrim(mm), tp, m, sweep)));
        if (m < 0.35) sc.cut(ms.map(pupilOf).filter(Boolean).map((pp) => item(pp.p)));
        return sc;
      },
    },
    count: {
      about: "Countdown: the eyes become a number that melts into the next one (3, 2, 1), then pop back as eyes.",
      intro: 0.4, outro: 0.45, hold: -1,
      prep(arg) {
        const n = clamp(parseInt(arg, 10) || 3, 1, 99);
        return { n, step: 0.9, fixed: true, hold: n * 0.9 - 0.4, sprites: Array.from({ length: n }, (_, i) => textSprite(String(n - i))) };
      },
      build(T, D, h, s) {
        const sc = new Scene();
        const m = this.amount(T, D);
        const ms = [eyeT(h.L, { ps: 1 - m * 3 }), eyeT(h.R, { ps: 1 - m * 3 })];
        if (m <= 0) return paintEyes(sc, ms);
        const k = clamp(Math.floor((T - this.intro + 0.4) / s.step), 0, s.n - 1);
        const into = (T - this.intro + 0.4) - k * s.step;   // time since this number arrived
        const cur = s.sprites[k], prev = s.sprites[Math.max(0, k - 1)];
        const sz = (sp) => Math.min(7, textScale(sp.n));
        const pop = k > 0 ? 1 + 0.18 * bump(into / 0.35) : 1;
        const tq = textPrim(cur, 64, 32, sz(cur), { sx: pop, sy: pop });
        if (k > 0 && into < 0.25) {
          const tp = textPrim(prev, 64, 32, sz(prev));
          sc.paint([item(tp, tq, easeInOut(into / 0.25))]);
        } else {
          sc.paint(ms.map((mm) => item(eyePrim(mm), tq, m)));
        }
        return sc;
      },
    },
    clock: {
      about: "The eyes become the time, colon blinking.",
      intro: 0.6, outro: 0.5, hold: 3,
      prep(arg) {
        let txt = String(arg || "").trim();
        if (!txt) { const d = new Date(); txt = `${d.getHours() % 12 || 12}:${String(d.getMinutes()).padStart(2, "0")}`; }
        return { on: textSprite(txt), off: textSprite(txt.replace(":", " ")) };
      },
      build(T, D, h, s) {
        const sc = new Scene();
        const m = this.amount(T, D);
        const ms = [eyeT(h.L, { ps: 1 - m * 3 }), eyeT(h.R, { ps: 1 - m * 3 })];
        if (m <= 0) return paintEyes(sc, ms);
        const sp = T > this.intro && T < D - this.outro && Math.floor(T * 2) % 2 ? s.off : s.on;
        const tp = textPrim(sp, 64, 32, textScale(sp.n));
        sc.paint(ms.map((mm) => item(eyePrim(mm), tp, m, T < this.intro ? 0.7 : 0)));
        return sc;
      },
    },
    // ── impossible moves ──
    orbit: {
      about: "The eyes swing around each other like twin stars, the one in front casting a dark halo over the one behind.",
      intro: 0, outro: 0, hold: 2.6,
      build(T, D, h) {
        // R starts at angle 0 (right), L at pi (left); z = sin(angle) > 0 is the far side: smaller, higher.
        const a = easeInOut(T / D) * Math.PI * 2;
        const cx = (h.L.cx + h.R.cx) / 2, cy = (h.L.cy + h.R.cy) / 2, half = (h.R.cx - h.L.cx) / 2;
        const z = [Math.sin(a + Math.PI), Math.sin(a)];
        const ms = [h.L, h.R].map((E, i) => {
          const th = a + (i ? 0 : Math.PI), s = 1 - 0.26 * z[i];
          return eyeT(E, { x: cx + Math.cos(th) * half, y: cy - z[i] * 6, sx: s, sy: s, look: [-Math.cos(th) * 0.8, 0] });
        });
        return paintEyes(new Scene(), ms, { front: z[0] < z[1] ? 0 : 1 });
      },
    },
    swap: {
      about: "Leapfrog: one eye hops over the other, then the other hops back.",
      intro: 0, outro: 0, hold: 2.2,
      build(T, D, h) {
        const hop = (t0) => easeInOut((T - t0) / 0.85);
        const p1 = hop(0.05), p2 = hop(1.15);
        const land = (t0) => bump((T - t0) / 0.22);
        const sq = Math.max(land(0.9), land(2.0));
        const A = h.L, B = h.R;
        let ax, ay, bx, by, front, as = 1, bs = 1;
        if (T < 1.1) {   // A goes over to the right, B ducks under to the left
          ax = lerp(A.cx, B.cx, p1); ay = A.cy - Math.sin(Math.PI * p1) * 17;
          bx = lerp(B.cx, A.cx, p1); by = B.cy + Math.sin(Math.PI * p1) * 5;
          bs = 1 - 0.25 * Math.sin(Math.PI * p1); front = 0;
        } else {         // B goes over back to the right, A ducks back to the left
          bx = lerp(A.cx, B.cx, p2); by = B.cy - Math.sin(Math.PI * p2) * 17;
          ax = lerp(B.cx, A.cx, p2); ay = A.cy + Math.sin(Math.PI * p2) * 5;
          as = 1 - 0.25 * Math.sin(Math.PI * p2); front = 1;
        }
        const ms = [eyeT(A, { x: ax, y: ay + sq * 3, sx: as * (1 + 0.14 * sq), sy: as * (1 - 0.2 * sq), look: [T < 1.1 ? 1 : -1, -0.3] }),
          eyeT(B, { x: bx, y: by + sq * 3, sx: bs * (1 + 0.14 * sq), sy: bs * (1 - 0.2 * sq), look: [T < 1.1 ? -1 : 1, -0.3] })];
        return paintEyes(new Scene(), ms, { front });
      },
    },
    peek: {
      about: "The eyes dash off the right edge... and one peeks back in from the left, looks around, then they both slide home.",
      intro: 0, outro: 0, hold: 3.8,
      build(T, D, h) {
        const sc = new Scene();
        if (T < 0.55) {
          const p = easeIn(T / 0.55);
          return paintEyes(sc, [h.L, h.R].map((E) => eyeT(E, { x: E.cx + p * 115, sx: 1 + 0.3 * bump(T / 0.55), sy: 1 - 0.15 * bump(T / 0.55), look: [1, 0] })));
        }
        if (T < 1.05) return sc;
        if (T < 2.75) {
          const t = T - 1.05;
          const inn = easeOutBack(t / 0.4) - easeIn((t - 1.45) / 0.25);
          const look = t < 0.6 ? [1, 0] : t < 1.0 ? [0.4, -1] : [1, 0.2];
          const blink = bump((t - 1.1) / 0.18);
          return paintEyes(sc, [eyeT(h.R, { x: -18 + inn * 27, y: h.R.cy + 4, rot: 0.28, sy: 1 - 0.9 * blink, look })]);
        }
        const p = easeOutBack((T - 2.75) / 0.9);
        return paintEyes(sc, [h.L, h.R].map((E) => eyeT(E, { x: E.cx - (1 - p) * 120, sx: 1 + 0.25 * bump((T - 2.75) / 0.6), look: T < 3.5 ? [1, 0] : null })));
      },
    },
    bounce: {
      about: "The pair shrinks and ricochets around the screen like a ball, squashing against the walls.",
      intro: 0, outro: 0, hold: 3.8,
      build(T, D, h) {
        const env = smooth(T / 0.45) * (1 - smooth((T - (D - 0.65)) / 0.65));
        const s = lerp(1, 0.55, env);
        const tx = tri(T * 0.62), ty = tri(T * 0.95 + 0.13);
        const ox = 38 * env * tx, oy = 20 * env * ty;
        const sqx = env * sat((Math.abs(tx) - 0.86) / 0.14), sqy = env * sat((Math.abs(ty) - 0.8) / 0.2);
        const vx = tri(T * 0.62 + 0.01) - tx, vy = tri(T * 0.95 + 0.14) - ty;
        const cx = (h.L.cx + h.R.cx) / 2, cy = (h.L.cy + h.R.cy) / 2;
        return paintEyes(new Scene(), [h.L, h.R].map((E) => eyeT(E, {
          x: cx + (E.cx - cx) * s * (1 - 0.25 * sqx) + ox, y: E.cy + (cy - E.cy) * 0 + oy,
          sx: s * (1 - 0.3 * sqx + 0.15 * sqy), sy: s * (1 - 0.3 * sqy + 0.15 * sqx), look: env > 0.3 ? [sgn(vx), sgn(vy) * 0.6] : null,
        })));
      },
    },
    merge: {
      about: "The eyes ooze together into one big cyclops eye, look around, then split apart like a cell dividing.",
      intro: 0, outro: 0, hold: 3.6,
      build(T, D, h) {
        const cx = (h.L.cx + h.R.cx) / 2;
        let p, s, k;
        if (T < 1.0) { p = easeInOut(T / 1.0); s = lerp(1, 1.25, p); k = 14; }
        else if (T < 2.4) { p = 1; s = 1.25 + 0.03 * Math.sin((T - 1) * 6); k = 14; }
        else { const q = (T - 2.4) / 1.2; p = 1 - easeOutBack(q); s = lerp(1.25, 1, easeInOut(q)); k = 14 * (1 - easeIn(q)); }
        const t = T - 1.0;
        const look = T < 1.0 ? [lerp(0, 0, p), 0] : t < 0.4 ? [0, 0] : t < 0.8 ? [-1, -0.2] : t < 1.2 ? [1, -0.2] : [0, 0];
        const blink = bump((T - 2.1) / 0.2);
        const ms = [h.L, h.R].map((E, i) => {
          const home = E.cx, x = lerp(home, cx, p) + (i ? 1 : -1) * 6 * bump((T - 2.4) / 0.5);
          return eyeT(E, { x, sx: s * (1 + 0.25 * bump((T - 2.4) / 0.5)), sy: s * (1 - 0.95 * blink), look: T > 1.0 && T < 2.5 ? look : null });
        });
        return paintEyes(new Scene(), ms, { k });
      },
    },
    roll: {
      about: "The whole face does a barrel roll and comes out dizzy, spiral pupils spinning.",
      intro: 0, outro: 0, hold: 3.0,
      build(T, D, h) {
        const cx = 64, cy = (h.L.cy + h.R.cy) / 2;
        const p = easeInOut(T / 1.3), a = p * Math.PI * 2, s = 1 - 0.34 * bump(T / 1.3);
        const ca = Math.cos(a), sa = Math.sin(a);
        const dizzy = T > 1.3;
        const wob = dizzy ? Math.sin(T * 13) * 2.5 * (1 - sat((T - 1.3) / 1.7)) : 0;
        const ms = [h.L, h.R].map((E) => {
          const dx = (E.cx - cx) * s, dy = (E.cy - cy) * s;
          return eyeT(E, { x: cx + ca * dx - sa * dy + wob, y: cy + sa * dx + ca * dy, rot: a, sx: s, sy: s,
            icon: dizzy && T < D - 0.25 ? 2 : -1, iconT: T, ps: dizzy ? 1 - easeIn((T - (D - 0.25)) / 0.25) : 1 });
        });
        return paintEyes(new Scene(), ms);
      },
    },
    stack: {
      about: "The left eye hops on top of the right one: a wobbly totem, peering at each other, then hops back down.",
      intro: 0, outro: 0, hold: 3.0,
      build(T, D, h) {
        const cx = 64, cy = (h.L.cy + h.R.cy) / 2, s = 0.82;
        const up = easeInOut(T / 0.6), down = easeInOut((T - 2.2) / 0.6);
        const p = up * (1 - down);
        const arc = Math.sin(Math.PI * (T < 1 ? up : down)) * 12;
        const wob = T > 0.6 && T < 2.2 ? Math.sin((T - 0.6) * 9) * 4 * Math.exp(-(T - 0.6) * 1.4) : 0;
        const land = Math.max(bump((T - 0.55) / 0.2), bump((T - 2.75) / 0.2));
        const look = T > 0.8 && T < 1.5 ? true : false;
        const top = eyeT(h.L, { x: lerp(h.L.cx, cx + wob, p), y: lerp(h.L.cy, cy - 15.5, p) - arc, sx: lerp(1, s, p) * (1 + 0.12 * land), sy: lerp(1, s, p) * (1 - 0.18 * land), rot: wob * 0.03, look: look ? [0, 1] : null });
        const bot = eyeT(h.R, { x: lerp(h.R.cx, cx + wob * 0.3, p), y: lerp(h.R.cy, cy + 15.5, p), sx: lerp(1, s, p) * (1 + 0.15 * land), sy: lerp(1, s, p) * (1 - 0.22 * land), look: look ? [0, -1] : null });
        return paintEyes(new Scene(), [top, bot], { front: 0 });
      },
    },
    melt: {
      about: "The eyes droop, drip and melt into puddles at the bottom of the screen, then pull themselves back up.",
      intro: 0, outro: 0, hold: 3.9,
      build(T, D, h) {
        const m = T < 1.4 ? easeIn(T / 1.4) : T < 2.3 ? 1 : 1 - easeOutBack((T - 2.3) / 1.0);
        const sc = new Scene();
        const ms = [h.L, h.R].map((E) => {
          const e = Object.assign({}, E.e);
          const bot0 = E.cy + e.h / 2, top0 = E.cy - e.h / 2;
          const bot = lerp(bot0, 63.5, sat(m) * 1), ht = Math.max(5, lerp(e.h, 8, m));
          e.h = ht; e.w = lerp(E.e.w, E.e.w * 1.5, sat(m)); e.rt = Math.min(e.rt, ht / 2);
          e.rb = lerp(E.e.rb, 3, sat(m)); e.lid = e.lid * (1 - sat(m)); e.cheek = e.cheek * (1 - sat(m));
          e.wave = 2.4 * bump(sat(m)); e.wavePh = T * 5;
          void top0;
          return eyeT(E, { e, y: bot - ht / 2, ps: 1 - sat(m * 2.5) });
        });
        paintEyes(sc, ms);
        const drops = [];
        for (const E of [h.L, h.R]) {
          for (let i = 0; i < 2; i++) {
            const t0 = 0.35 + i * 0.45 + (E.e.inner > 0 ? 0 : 0.2);
            const t = T - t0;
            if (t < 0 || t > 0.6) continue;
            const y = E.cy + E.e.h / 2 * (1 - m) + 2 + 60 * t * t * 2.5;
            if (y < 62) drops.push(item(prim(P_CIRCLE, { x: E.cx + (i ? 8 : -7), y, r: 1.8 })));
          }
        }
        return sc.paint(drops);
      },
    },
    // ── displays ──
    scan: {
      about: "The eyes flatten into one visor with a light sweeping back and forth: 'let me look at that'.",
      intro: 0.45, outro: 0.45, hold: 2.4,
      build(T, D, h) {
        const sc = new Scene();
        const m = this.amount(T, D);
        const cy = (h.L.cy + h.R.cy) / 2;
        const ms = [eyeT(h.L, { ps: 1 - m * 3 }), eyeT(h.R, { ps: 1 - m * 3 })];
        if (m <= 0) return paintEyes(sc, ms);
        const visor = prim(P_RING, { x: 64, y: cy, hw: 52, hh: 7, r: 7, t: 0.75 });
        sc.paint(ms.map((mm) => item(eyePrim(mm), visor, m)), 4);
        if (m > 0.6) {
          const g = (m - 0.6) / 0.4;
          const sweepX = (t) => 64 + 41 * Math.sin((t - this.intro) * 2.8);
          const vx = sweepX(T) - sweepX(T - 0.05);
          sc.paint([0, 1, 2].map((i) => item(prim(P_BOX, {
            x: sweepX(T - i * 0.07) , y: cy, hw: (7 - i * 2.2) * g, hh: (4 - i * 1.0) * g, r: 4,
          }))).filter((_, i) => i === 0 || Math.abs(vx) > 0.6));
        }
        return sc;
      },
    },
    loading: {
      about: "The eyes shrink to two dots that chase each other round in a circle: a spinner made of eyes.",
      intro: 0.5, outro: 0.5, hold: 2.2,
      build(T, D, h) {
        const sc = new Scene();
        const m = this.amount(T, D);
        const cy = (h.L.cy + h.R.cy) / 2, spin = T * 6.2;
        const pos = (a) => [64 + Math.cos(a) * 17, cy + Math.sin(a) * 16];
        const s = lerp(1, 0.3, m);
        const ms = [h.L, h.R].map((E, i) => {
          const [x, y] = pos(spin + (i ? 0 : Math.PI));
          return eyeT(E, { x: lerp(E.cx, x, m), y: lerp(E.cy, y, m), sx: s, sy: s, ps: 1 - m * 2.5 });
        });
        paintEyes(sc, ms);
        if (m > 0.8) {
          const tail = [];
          for (const off of [0, Math.PI]) {
            for (let i = 1; i <= 3; i++) {
              const [x, y] = pos(spin + off - i * 0.55);
              tail.push(item(prim(P_CIRCLE, { x, y, r: (3.6 - i * 0.8) * (m - 0.8) / 0.2 })));
            }
          }
          sc.paint(tail);
        }
        return sc;
      },
    },
    listen: {
      about: "The eyes split into equalizer bars that dance to the sound (the voice level, if there is one).",
      intro: 0.45, outro: 0.45, hold: 3,
      build(T, D, h, s, face) {
        const sc = new Scene();
        const m = this.amount(T, D);
        const ms = [eyeT(h.L, { ps: 1 - m * 3 }), eyeT(h.R, { ps: 1 - m * 3 })];
        if (m <= 0) return paintEyes(sc, ms);
        const lvl = face && face.level >= 0 ? face.level : -1;
        const items = ms.map((mm, e) => {
          const hs = [0, 1, 2].map((i) => {
            const n = noise(T * 7 + i * 3.1 + e * 9.7, 17);
            const v = lvl >= 0 ? sat(lvl * (0.6 + 0.8 * n)) : n;
            return 2.5 + 13.5 * v * m;
          });
          return item(eyePrim(mm), prim(P_BARS, { x: mm.x, y: mm.y, n: 3, gap: 11, hw: 3.5, hs }), m);
        });
        sc.paint(items);
        return sc;
      },
    },
    glitch: {
      about: "The eyes tear into sliding bands and static for a moment, like a bad signal.",
      intro: 0, outro: 0, hold: 1.3,
      build(T, D, h) {
        const sc = new Scene();
        sc.step = Math.floor(T * 22);
        sc.glitch = Math.pow(bump(T / D), 0.6);
        const j = hash(sc.step * 3) < 0.3 * sc.glitch;
        paintEyes(sc, [h.L, h.R].map((E, i) => eyeT(E, j ? { sy: 0.35 + hash(sc.step + i) * 0.5, x: E.cx + (hash(sc.step * 5 + i) - 0.5) * 10 } : {})));
        return sc;
      },
    },
  };
  for (const name in TRICKS) {
    const tr = TRICKS[name];
    tr.name = name;
    // How far into its shape a held trick is: 0 = eyes, 1 = fully the trick.
    tr.amount = function (T, D) {
      if (!this.intro && !this.outro) return 1;
      const a = this.intro ? easeInOut(T / this.intro) : 1;
      const b = this.outro && D !== Infinity ? easeInOut((T - (D - this.outro)) / this.outro) : 0;
      return sat(a * (1 - b));
    };
  }

  // The ones the face does by itself now and then when nothing is going on (inner life).
  const IDLE_TRICKS = [["swap"], ["orbit"], ["peek"], ["roll"], ["merge"], ["stack"], ["pupils", "star"], ["bounce"], ["melt"]];

  // ── the face ─────────────────────────────────────────────────────────────────────────────────────────────────────

  function cloneEye(e) { return Object.assign({}, e); }
  function morphEye(c, t, f) { for (const k in EYE_KEYS) c[k] += (t[k] - c[k]) * f; }
  const rand = (a, b) => a + Math.random() * (b - a);
  const randInt = (a, b) => Math.floor(rand(a, b));   // b exclusive, as Arduino's random()

  class CompanionFace {
    constructor(canvas, options) {
      options = options || {};
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.theme = options.theme || "dashboard";
      this.pixel = !!options.pixel;           // draw the OLED's 128x64 pixels instead of smooth shapes
      this.glow = options.glow !== false;
      this.color = options.color || "#ffffff";
      this.idleTricks = options.idleTricks !== false;
      this.pack = DEFAULT_PACK;
      this.emotion = "neutral";
      this.asleep = false;
      this.talking = false;
      this.mouthLevel = 0;
      this.level = -1;                        // sound level for the listen trick (-1 = none)
      this.pan = 0; this.tilt = 0; this.targetPan = 0; this.targetTilt = 0;

      this.variant = 0;                       // which of the emotion's looks
      this.lastLook = {};                     // the look each emotion had last time
      const look = this.pack.looks.neutral[0];
      this.curL = cloneEye(look.l);
      this.curR = cloneEye(look.r);
      this.smile = 0;
      this.blink = 1; this.blinkClosing = false;
      this.gazeX = 0; this.gazeY = 0; this.gazeTX = 0; this.gazeTY = 0;
      this.pupilX = 0; this.pupilY = 0; this.pupilTX = 0; this.pupilTY = 0;
      this.pop = 0; this.squint = 0; this.tearY = -1; this.thinkDots = 0;
      this.hearts = [{}, {}, {}]; this.heartSide = false; this.zeds = [{}, {}, {}];
      this.breath = 0; this.twitch = 0; this.mouth = 0; this.jitterX = 0;
      this.trick = null;
      this.queue = [];
      this.rafId = null;
      this.k = 4;              // raster pixels per logical pixel in smooth mode (adapts to speed)
      const now = performance.now();
      this.t0 = now; this.last = now; this.emotionSince = now;
      this.nextBlink = now + 3000; this.nextSaccade = now + 1500; this.nextPupil = now + 900; this.nextSquint = now + 9000;
      this.nextTear = now; this.nextDot = now; this.nextHeart = now; this.nextZed = now; this.nextTwitch = now + 6000;
      this.nextIdleTrick = now + rand(20000, 40000);
      this.lastStep = now;
    }

    // ── controls (the hub's choreography and the old API) ──

    setTheme(theme) { this.theme = theme; }
    setPixelMode(on) { this.pixel = !!on; }
    setPack(json) { try { this.pack = parsePack(json, DEFAULT_PACK); } catch (_) { this.pack = DEFAULT_PACK; } this.setEmotion(this.emotion, true); }

    // v: which of the emotion's looks (0 = its main one; the brain picks); none = one at random, not the one it had
    // last time (or the look it has now, if it's the emotion already showing). As face.cpp setEmotion.
    setEmotion(name, force, v) {
      const key = String(name || "neutral").toLowerCase();
      const looks = this.pack.looks[key];
      if (!looks) return;
      const now = performance.now(), n = looks.length;
      let pick;
      if (typeof v === "number" && v >= 0) pick = Math.floor(v) % n;
      else if (key === this.emotion) pick = this.variant < n ? this.variant : 0;
      else if (n > 1) { pick = Math.floor(Math.random() * (n - 1)); if (pick >= (this.lastLook[key] || 0)) pick++; }
      else pick = 0;
      if (key === this.emotion && pick !== this.variant) this.pop = 0.6;   // a new look, same emotion: a smaller spring
      if (key !== this.emotion || force) {
        this.pop = 1;
        this.emotionSince = now;
        this.tearY = -1; this.nextTear = now + 1500;
        this.thinkDots = 0;
        this.hearts.forEach((hh) => { hh.alive = false; });
        this.nextHeart = now + 200;
      }
      this.emotion = key;
      this.variant = pick;
      this.lastLook[key] = pick;
      const look = looks[pick];
      this.gazeTX = look.gx; this.gazeTY = look.gy;
    }

    get look() { const looks = this.pack.looks[this.emotion]; return looks[this.variant] || looks[0]; }

    setAsleep(on) {
      on = !!on;
      if (on === this.asleep) return;
      const now = performance.now();
      this.asleep = on;
      if (on) {
        this.zeds.forEach((z) => { z.alive = false; });
        this.nextZed = now + 800; this.nextTwitch = now + rand(5000, 9000);
        this.gazeTX = this.gazeTY = 0;
        this.stopTrick(true);
      } else {
        this.pop = 1; this.blink = 0;
        this.setEmotion(this.emotion, false);
      }
    }

    setPose(panDeg, tiltDeg) {
      if (typeof panDeg === "number" && Number.isFinite(panDeg)) this.targetPan = clamp(panDeg, -45, 45);
      if (typeof tiltDeg === "number" && Number.isFinite(tiltDeg)) this.targetTilt = clamp(tiltDeg, -35, 35);
    }

    applyChoreography(payload) {
      if (!payload || typeof payload !== "object") return;
      if (payload.emo) this.setEmotion(payload.emo, false, payload.v);
      if (typeof payload.asleep === "boolean") this.setAsleep(payload.asleep);
      this.setPose(payload.pan, payload.tilt);
      if (payload.trick === "stop") this.stopTrick(false);
      else if (payload.trick) this.play(payload.trick, payload.arg, payload.ms);
    }

    setTalking(on, level) {
      this.talking = !!on;
      this.mouthLevel = typeof level === "number" ? clamp(level, 0, 1) : (on ? 0.45 : 0);
    }
    setLevel(level) { this.level = typeof level === "number" ? clamp(level, 0, 1) : -1; }
    triggerBlink() { this.blinkClosing = true; }

    // ── tricks ──

    /** Play a trick (COMPANION_TRICKS). arg: its text / object / number. ms: hold this long (< 0: until stopTrick). */
    play(name, arg, ms) {
      const key = String(name || "").toLowerCase();
      if (key === "stop") { this.stopTrick(false); return true; }
      const tr = TRICKS[key];
      if (!tr || this.asleep) return false;
      const s = tr.prep ? tr.prep(arg, ms) : {};
      let hold = tr.hold;
      if (s.hold != null) hold = s.hold;
      if ((tr.intro || tr.outro) && !s.fixed && typeof ms === "number" && ms !== 0) {
        hold = ms < 0 ? Infinity : Math.max(0.2, ms / 1000 - tr.intro - tr.outro);
      }
      if (hold < 0) hold = 1.5;
      this.trick = { tr, s, start: performance.now(), D: tr.intro + hold + tr.outro };
      return true;
    }
    /** Ends a held trick (with its outro), or cuts any trick short (now = true). */
    stopTrick(now) {
      const t = this.trick;
      if (!t) return;
      if (now || !(t.tr.intro || t.tr.outro)) { this.trick = null; return; }
      const T = (performance.now() - t.start) / 1000;
      if (T < t.D - t.tr.outro) t.D = Math.max(T, t.tr.intro) + t.tr.outro;
    }
    get trickName() { return this.trick ? this.trick.tr.name : null; }

    start() {
      if (this.rafId !== null) return;
      const tick = (now) => {
        this.step(now);
        this.render(now);
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);
    }
    stop() {
      if (this.rafId !== null) { cancelAnimationFrame(this.rafId); this.rafId = null; }
    }

    // ── animation (face.cpp stepAnimation, in time instead of frames: 1 frame = 1/30 s) ──

    get sleepLook() { return this.asleep; }
    step(now) {
      const dt = clamp((now - this.last) / 1000, 0.001, 0.1);
      this.last = now;
      const fr = dt * 30;
      const ap = (f) => 1 - Math.pow(1 - f, fr);
      const dec = (v, f) => v * Math.pow(f, fr);
      this.pan = lerp(this.pan, this.targetPan, 1 - Math.exp(-8 * dt));
      this.tilt = lerp(this.tilt, this.targetTilt, 1 - Math.exp(-8 * dt));

      const look = this.look;
      const sleep = this.sleepLook;
      const f = sleep ? 0.12 : 0.25;
      morphEye(this.curL, sleep ? this.pack.asleep : look.l, ap(f));
      morphEye(this.curR, sleep ? this.pack.asleep : look.r, ap(f));
      this.smile = lerp(this.smile, sleep ? 0 : look.smile, ap(f));
      this.pop = dec(this.pop, 0.82);
      this.squint = dec(this.squint, 0.85);

      if (sleep) {
        this.breath += 0.035 * fr;
        this.blink = 0; this.blinkClosing = false;
        this.twitch = dec(this.twitch, 0.8);
        if (now >= this.nextTwitch) { this.twitch = 1; this.nextTwitch = now + rand(6000, 12000); }
        if (now >= this.nextZed) {
          const z = this.zeds.find((zz) => !zz.alive);
          if (z) {
            z.alive = true; z.age = 0; z.y = H / 2 - 6;
            z.x = Math.min(this.pack.cyclops ? W / 2 + this.curL.w / 2 + 2 : W / 2 + this.pack.gap / 2 + this.curL.w + 2, 108);
          }
          this.nextZed = now + rand(1100, 1700);
        }
        for (const z of this.zeds) {
          if (!z.alive) continue;
          z.age += 0.012 * fr; z.y -= 0.32 * fr; z.x += 0.22 * fr;
          if (z.age >= 1 || z.y < -12) z.alive = false;
        }
        this.gazeX = lerp(this.gazeX, 0, ap(0.2)); this.gazeY = lerp(this.gazeY, 0, ap(0.2));
        this.mouth = lerp(this.mouth, 0, ap(0.3));
        return;
      }

      if (this.blinkClosing) {
        this.blink += 0.45 * fr;
        if (this.blink >= 1) { this.blink = 1; this.blinkClosing = false; }
      } else if (this.blink > 0) {
        this.blink = Math.max(0, this.blink - 0.28 * fr);
      }

      if (now >= this.nextBlink) {
        this.blinkClosing = true;
        this.nextBlink = now + rand(2200, 6000);
        if (Math.random() < 0.2) this.nextBlink = now + 400;   // a double blink now and then
      }
      const looksSomewhere = look.gx !== 0 || look.gy !== 0;
      if (now >= this.nextSaccade && !looksSomewhere) {
        this.gazeTX = randInt(-8, 9); this.gazeTY = randInt(-4, 5);
        if (Math.random() < 0.4) this.gazeTX = this.gazeTY = 0;
        this.nextSaccade = now + rand(1200, 4000);
      }
      if (now >= this.nextPupil) {
        if (Math.random() < 0.35) { this.pupilTX = rand(-0.25, 0.25); this.pupilTY = rand(-0.2, 0.2); }
        else { this.pupilTX = rand(-0.9, 0.9); this.pupilTY = rand(-0.6, 0.6); }
        this.nextPupil = now + rand(600, 2600);
      }
      if (now >= this.nextSquint && this.emotion === "neutral") { this.squint = 1; this.nextSquint = now + rand(8000, 16000); }

      // Inner life: a small trick now and then, when nothing else is going on.
      if (this.idleTricks && now >= this.nextIdleTrick) {
        if (!this.trick && !this.talking && this.emotion === "neutral") {
          const [n, a] = IDLE_TRICKS[randInt(0, IDLE_TRICKS.length)];
          this.play(n, a);
        }
        this.nextIdleTrick = now + rand(45000, 110000);
      }

      const fx = look.fx;
      if (fx.includes("tear")) {
        if (this.tearY < 0 && now >= this.nextTear) this.tearY = 0;
        if (this.tearY >= 0) {
          this.tearY += 0.7 * fr;
          if (this.tearY > H) { this.tearY = -1; this.nextTear = now + rand(2500, 5000); }
        }
      }
      if (fx.includes("dots") && now >= this.nextDot) { this.thinkDots = (this.thinkDots + 1) % 4; this.nextDot = now + 420; }
      if (fx.includes("hearts") && now >= this.nextHeart) {
        const hh = this.hearts.find((x) => !x.alive);
        if (hh) {
          hh.alive = true; hh.age = 0; this.heartSide = !this.heartSide;
          hh.x = this.heartSide ? W / 2 + this.pack.gap / 2 + this.curR.w + 2 : W / 2 - this.pack.gap / 2 - this.curL.w - 9;
          if (this.pack.cyclops) hh.x = this.heartSide ? W / 2 + this.curL.w / 2 + 3 : W / 2 - this.curL.w / 2 - 10;
          hh.y = H / 2 + 6;
        }
        this.nextHeart = now + rand(600, 1000);
      }
      for (const hh of this.hearts) {
        if (!hh.alive) continue;
        hh.age += 0.015 * fr; hh.y -= 0.45 * fr;
        if (hh.age >= 1 || hh.y < -6) hh.alive = false;
      }
      const frame = Math.floor(now / 33.3);
      if (frame !== this.lastFrame) {
        this.lastFrame = frame;
        this.jitterX = fx.includes("shake") && frame % 3 === 0 ? randInt(-1, 2) : 0;
      }
      const goal = this.talking ? clamp(0.15 + this.mouthLevel * 4, 0.15, 1) : 0;
      this.mouth = lerp(this.mouth, goal, ap(this.talking ? 0.5 : 0.3));
      this.gazeX = lerp(this.gazeX, this.gazeTX, ap(0.35)); this.gazeY = lerp(this.gazeY, this.gazeTY, ap(0.35));
      this.pupilX = lerp(this.pupilX, this.pupilTX, ap(0.5)); this.pupilY = lerp(this.pupilY, this.pupilTY, ap(0.5));
    }

    // Where the eyes are this frame, and their pupils (face.cpp render / drawEye).
    home(now) {
      const pack = this.pack, look = this.look, fx = look.fx, sleep = this.sleepLook;
      const frame = now / 33.3;
      const lively = !sleep && !this.trick;
      let bob = sleep ? Math.sin(this.breath) * 2 : -this.mouth * 2;
      if (lively && fx.includes("bounce")) bob -= Math.abs(Math.sin(frame * 0.18)) * 3;
      const sway = lively && fx.includes("wobble") ? Math.sin(frame * 0.08) * 3 : 0;
      let cy = H / 2 + pack.y + this.gazeY + bob - this.tilt * 0.22;
      if (this.talking && pack.mouth !== "never") cy -= 2;
      const gx = this.gazeX + this.jitterX + sway + this.pan * 0.22;
      let hScale = (1 + this.pop * look.pop) * (1 - this.squint * 0.4);
      if (sleep) hScale += this.twitch * 2.5;
      if (pack.mouth === "never" && !sleep) hScale *= 1 + this.mouth * 0.12;   // eyes-only: they swell with the voice

      const mk = (e, cx, inner) => {
        const w = e.w, h = Math.max(2, e.h * hScale * (1 - this.blink));
        const eff = { w, h, rt: clamp(e.rt, 0, Math.min(w, h) / 2), rb: clamp(e.rb, 0, Math.min(w, h) / 2),
          st: e.st, sb: e.sb, lid: e.lid, cheek: e.cheek, inner, outline: pack.outline };
        const E = { e: eff, cx: cx - inner * e.dx, cy: cy + e.dy, outline: pack.outline, pupil: null };
        if (pack.glint && h > 12 && !sleep) E.pupil = this.pupilFor(E);
        return E;
      };
      if (pack.cyclops) {
        const L = mk(this.curL, W / 2 + gx, 1);
        return { L, R: L, cyclops: true, cy, hScale };
      }
      const L = mk(this.curL, W / 2 - pack.gap / 2 - this.curL.w / 2 + gx, 1);
      const R = mk(this.curR, W / 2 + pack.gap / 2 + this.curR.w / 2 + gx, -1);
      return { L, R, cyclops: false, cy, hScale };
    }

    // The pupil, as drawEye: in the middle of the part of the eye that shows, as far out as the pupils look.
    pupilFor(E) {
      const e = E.e;
      const inside = (x, y) => sdEye(x - E.cx, y - E.cy, e) <= 0;
      const r = clamp(e.w * 0.14, 3, 6);
      const x0 = Math.floor(E.cx - e.w / 2), x1 = Math.ceil(E.cx + e.w / 2);
      const y0 = Math.floor(E.cy - e.h / 2), y1 = Math.ceil(E.cy + e.h / 2);
      let top = -1, bot = -1;
      for (let y = y0; y < y1; y++) if (inside(E.cx, y + 0.5)) { if (top < 0) top = y; bot = y; }
      if (top < 0) return null;
      const vcy = (top + bot + 1) * 0.5;
      let left = -1, right = -1;
      for (let x = x0; x < x1; x++) if (inside(x + 0.5, vcy)) { if (left < 0) left = x; right = x; }
      if (left < 0) return null;
      const vcx = (left + right + 1) * 0.5;
      const roomX = Math.max(0, (right - left + 1) * 0.5 - r - 2), roomY = Math.max(0, (bot - top + 1) * 0.5 - r - 1.5);
      const px = clamp(this.pupilX + this.gazeX / 12, -1, 1), py = clamp(this.pupilY + this.gazeY / 8, -1, 1);
      const pcx = vcx + px * roomX, pcy = vcy + py * roomY;
      const hx = Math.floor(pcx - r * 0.5), hy = Math.floor(pcy - r * 0.55);
      return { ox: pcx - E.cx, oy: pcy - E.cy, r, roomX, roomY, vx: vcx - E.cx, vy: vcy - E.cy,
        hl: !E.outline && r >= 4 && inside(hx + 0.5, hy + 0.5), hx: hx + 1 - E.cx, hy: hy + 1 - E.cy };
    }

    // The normal face: eyes, pupils and the emotion's flourishes (face.cpp render, drawFlourishes, drawZeds).
    faceScene(now, hm) {
      const sc = new Scene();
      const pack = this.pack, look = this.look, fx = look.fx;
      const frame = Math.floor(now / 33.3);
      const eyes = hm.cyclops ? [eyeT(hm.L)] : [eyeT(hm.L), eyeT(hm.R)];
      paintEyes(sc, eyes);
      const seg = (x0, y0, x1, y1) => item(prim(P_SEG, { x: 0, y: 0, ax: x0 + 0.5, ay: y0 + 0.5, bx: x1 + 0.5, by: y1 + 0.5, r: 0.55 }));
      const spr = (sp, x, y) => item(prim(P_SPRITE, { x: x + sp.w / 2, y: y + sp.h / 2, sp, ss: 1 }));
      const disc = (x, y, r) => item(prim(P_CIRCLE, { x: x + 0.5, y: y + 0.5, r: Math.sqrt(r * r + r) }));
      const L = hm.L, R = hm.R;
      const leftOuter = L.cx - L.e.w / 2, rightOuter = hm.cyclops ? L.cx + L.e.w / 2 : R.cx + R.e.w / 2;
      const lo = Math.floor(leftOuter), ro = Math.floor(rightOuter);
      const eyeTop = Math.floor(hm.cy - this.curL.h * hm.hScale / 2), eyeBottom = Math.floor(hm.cy + this.curL.h * hm.hScale / 2);
      const out = [];
      if (this.sleepLook) {
        for (const z of this.zeds) {
          if (!z.alive || (z.age > 0.8 && frame % 2 === 0)) continue;
          const s = z.age < 0.33 ? 4 : z.age < 0.66 ? 6 : 8;
          const x = Math.floor(z.x), y = Math.floor(z.y) - s;
          if (x < 0 || x >= W - 4 || y < 0) continue;
          for (let b = 0; b < (s >= 8 ? 2 : 1); b++) {
            out.push(seg(x + b, y, x + s + b, y), seg(x + s + b, y, x + b, y + s), seg(x + b, y + s, x + s + b, y + s));
          }
        }
        return sc.paint(out);
      }
      if (this.trick) return sc;
      const since = now - this.emotionSince;
      if (fx.includes("pop") && since < 900) out.push(spr(SPR_BANG, 116, 4));
      if (fx.includes("blush")) {
        for (let i = 0; i < 2; i++) {
          const lx = lo - 8 + i * 3, rx = ro + 3 + i * 3;
          out.push(seg(lx, eyeBottom + 1, lx + 3, eyeBottom - 3), seg(rx, eyeBottom + 1, rx + 3, eyeBottom - 3));
        }
      }
      if (fx.includes("tear") && this.tearY >= 0) {
        const tx = ro - 3, ty = eyeBottom + Math.floor(this.tearY);
        out.push(disc(tx, ty, 2), seg(tx, ty - 5, tx, ty - 2));
      }
      if (fx.includes("dots")) for (let i = 0; i < this.thinkDots; i++) out.push(disc(W - 26 + i * 8, 9, 2));
      if (fx.includes("steam") && Math.floor(frame / 6) % 2 === 0) {
        out.push(seg(lo - 4, eyeTop - 4, lo - 2, eyeTop - 9), seg(ro + 4, eyeTop - 4, ro + 2, eyeTop - 9));
      }
      if (fx.includes("hearts")) {
        for (const hh of this.hearts) {
          if (!hh.alive || (hh.age > 0.8 && frame % 2 === 0)) continue;
          out.push(spr(SPR_HEART, Math.floor(hh.x), Math.floor(hh.y)));
        }
      }
      if (fx.includes("question")) out.push(spr(SPR_QUESTION, 112, 3 + Math.floor(Math.sin(frame * 0.15) * 2)));
      if (fx.includes("sparkle")) {
        const a = Math.floor(frame / 5) % 2 === 0;
        const pts = [a ? lo - 6 : lo - 5, a ? eyeTop + 3 : eyeBottom - 5, a ? ro + 6 : ro + 5, a ? eyeBottom - 4 : eyeTop + 2];
        for (let q = 0; q < 2; q++) {
          const x = pts[q * 2], y = pts[q * 2 + 1];
          out.push(seg(x - 2, y, x + 2, y), seg(x, y - 2, x, y + 2));
        }
      }
      // A mouth, for packs that have one (Rocky's is eyes only).
      const mcx = W / 2 + Math.floor(this.gazeX * 0.5), my0 = Math.floor(hm.cy + this.curL.h * 0.5);
      if (this.mouth >= 0.05 && pack.mouth !== "never") {
        const mh = 2 + Math.floor(this.mouth * 9), mw = 20 + Math.floor(this.mouth * 8);
        let my = my0 + 4;
        if (my + mh > H - 1) my = H - 1 - mh;
        out.push(item(prim(P_BOX, { x: mcx - Math.floor(mw / 2) + mw / 2, y: my + mh / 2, hw: mw / 2, hh: mh / 2, r: Math.min(mh / 2, 4) })));
      }
      sc.paint(out);
      return sc;
    }

    /** The frame for this moment, as a Scene (also used by the gallery to read the OLED pixels). */
    scene(now) {
      const hm = this.home(now);
      if (this.trick) {
        const t = this.trick, T = (now - t.start) / 1000;
        if (T >= t.D) {
          this.trick = null;
          if (this.queue.length) { const [n, a, m] = this.queue.shift(); this.play(n, a, m); }
        } else {
          const h = hm.cyclops ? { L: hm.L, R: Object.assign({}, hm.L, { e: Object.assign({}, hm.L.e, { inner: -1 }) }) } : hm;
          return t.tr.build(T, t.D, h, t.s, this);
        }
      }
      return this.faceScene(now, hm);
    }

    /** The OLED frame as 128x64 bits (1 = lit), for previews and tests. */
    pixels(now) {
      const A = new Float32Array(W * H);
      DOT_FILL = 1;
      rasterize(this.scene(now ?? performance.now()), A, 1, true);
      return A;
    }

    render(now) {
      const ctx = this.ctx, cw = this.canvas.width, ch = this.canvas.height;
      const bg = this.theme === "mirror" ? "#000000" : "#070A0F";
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, cw, ch);
      const scale = Math.min(cw / W, ch / H) * 0.96;
      const ox = (cw - W * scale) / 2, oy = (ch - H * scale) / 2;
      const sc = this.scene(now);
      const k = this.pixel ? 1 : this.k;
      const t0 = performance.now();
      if (!this.buf || this.buf.k !== k) {
        this.buf = { k, A: new Float32Array(W * k * H * k), canvas: document.createElement("canvas") };
        this.buf.canvas.width = W * k; this.buf.canvas.height = H * k;
        this.buf.ctx = this.buf.canvas.getContext("2d");
        this.buf.img = this.buf.ctx.createImageData(W * k, H * k);
      }
      const A = this.buf.A;
      A.fill(0);
      DOT_FILL = this.pixel ? 1 : 0.9;
      rasterize(sc, A, k, this.pixel);
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(this.color.slice(i, i + 2), 16));
      if (this.pixel) {
        // The OLED: each lit pixel a little square, with the dark grid between them showing.
        ctx.fillStyle = this.color;
        if (this.glow) { ctx.shadowColor = this.color; ctx.shadowBlur = scale * 1.6; }
        const gap = scale > 3 ? Math.max(0.6, scale * 0.14) : 0;
        for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
          if (A[y * W + x] > 0) ctx.fillRect(ox + x * scale, oy + y * scale, scale - gap, scale - gap);
        }
      } else {
        const d = this.buf.img.data;
        for (let i = 0, n = A.length; i < n; i++) {
          const a = A[i];
          d[i * 4] = r; d[i * 4 + 1] = g; d[i * 4 + 2] = b; d[i * 4 + 3] = a * 255;
        }
        this.buf.ctx.putImageData(this.buf.img, 0, 0);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        if (this.glow) {
          ctx.globalAlpha = 0.55;
          ctx.filter = `blur(${Math.max(2, scale * 1.8)}px)`;
          ctx.drawImage(this.buf.canvas, ox, oy, W * scale, H * scale);
          ctx.filter = "none";
          ctx.globalAlpha = 1;
        }
        ctx.drawImage(this.buf.canvas, ox, oy, W * scale, H * scale);
        // Keep up: fewer raster pixels if a frame takes too long, more when there's time.
        const spent = performance.now() - t0;
        const want = clamp(Math.ceil(scale * (global.devicePixelRatio || 1) / 1.5), 2, 5);
        if (spent > 14 && this.k > 2) this.k--;
        else if (spent < 5 && this.k < want) this.k++;
        else if (this.k > want) this.k = want;
      }
      ctx.restore();
    }
  }

  global.COMPANION_EMOTIONS = EMOTIONS;
  global.COMPANION_TRICKS = Object.keys(TRICKS).map((name) => ({ name, about: TRICKS[name].about }));
  global.COMPANION_ICONS = ICONS.slice();
  global.CompanionFace = CompanionFace;
  // For tests and the gallery: the engine's parts.
  global.EyeEngine = { W, H, Scene, rasterize, prim, item, sdEye, sdIcon, textSprite, TRICKS, ICONS, hash, parsePack, ROCKY_PACK };
})(window);
