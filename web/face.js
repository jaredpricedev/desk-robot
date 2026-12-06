/**
 * Shared 12-expression eyes-only vector face renderer (Canvas 2D) matching Rocky's V2 OLED look.
 * Expressions: neutral, happy, sad, angry, surprised, sleepy, thinking,
 *              curious, skeptical, excited, love, confused (+ blinking, pop overshoot & asleep).
 */
(function (global) {
  "use strict";

  const EMOTIONS = [
    "neutral",
    "happy",
    "sad",
    "angry",
    "surprised",
    "sleepy",
    "thinking",
    "curious",
    "skeptical",
    "excited",
    "love",
    "confused",
  ];

  // Exact rocky.json eye geometry scaled up cleanly (~2.2x) for crisp, expressive eyes-only display
  function eye(w, h, r, st = 0, lid = 0, cheek = 0, dy = 0) {
    return { w, h, r, slant: st, lid, cheek, dy };
  }

  const LOOKS = {
    neutral:   { l: eye(76, 76, 26),                    r: eye(76, 76, 26),                    gx: 0,   gy: 0,   pop: 0.12, fx: [] },
    happy:     { l: eye(80, 80, 26, 0, 0, 38),          r: eye(80, 80, 26, 0, 0, 38),          gx: 0,   gy: -2,  pop: 0.16, fx: ["blush"] },
    sad:       { l: eye(72, 58, 22, -20, 10),           r: eye(72, 58, 22, -20, 10),           gx: 0,   gy: 8,   pop: 0.10, fx: ["tear"] },
    angry:     { l: eye(76, 54, 18, 22, 0),             r: eye(76, 54, 18, 22, 0),             gx: 0,   gy: 0,   pop: 0.15, fx: ["steam", "shake"] },
    surprised: { l: eye(84, 98, 42),                    r: eye(84, 98, 42),                    gx: 0,   gy: -4,  pop: 0.30, fx: ["pop"] },
    sleepy:    { l: eye(76, 58, 22, 0, 32),             r: eye(76, 58, 22, 0, 32),             gx: 0,   gy: 6,   pop: 0.08, fx: [] },
    thinking:  { l: eye(68, 68, 24, 0, 12),             r: eye(68, 68, 24, 0, 12),             gx: 16,  gy: -12, pop: 0.12, fx: ["dots"] },
    curious:   { l: eye(68, 68, 24),                    r: eye(86, 90, 34, 0, 0, 0, -5),       gx: -12, gy: -7,  pop: 0.16, fx: [] },
    skeptical: { l: eye(76, 84, 28, -7),                r: eye(76, 76, 26, 0, 38),             gx: 10,  gy: 0,   pop: 0.12, fx: [] },
    excited:   { l: eye(84, 88, 36, 0, 0, 24),          r: eye(84, 88, 36, 0, 0, 24),          gx: 0,   gy: -4,  pop: 0.25, fx: ["sparkle", "bounce"] },
    love:      { l: eye(80, 76, 30, 0, 0, 28),          r: eye(80, 76, 30, 0, 0, 28),          gx: 0,   gy: 0,   pop: 0.20, fx: ["hearts", "blush"] },
    confused:  { l: eye(72, 80, 28, -11),               r: eye(64, 54, 22, 9, 0, 0, 9),        gx: 4,   gy: 2,   pop: 0.14, fx: ["question", "wobble"] },
  };

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function cloneEye(e) {
    return { w: e.w, h: e.h, r: e.r, slant: e.slant, lid: e.lid, cheek: e.cheek, dy: e.dy };
  }

  function morphEye(cur, tgt, f) {
    cur.w = lerp(cur.w, tgt.w, f);
    cur.h = lerp(cur.h, tgt.h, f);
    cur.r = lerp(cur.r, tgt.r, f);
    cur.slant = lerp(cur.slant, tgt.slant, f);
    cur.lid = lerp(cur.lid, tgt.lid, f);
    cur.cheek = lerp(cur.cheek, tgt.cheek, f);
    cur.dy = lerp(cur.dy, tgt.dy, f);
  }

  class CompanionFace {
    constructor(canvas, options) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.theme = (options && options.theme) || "dashboard";
      this.emotion = "neutral";
      this.asleep = false;
      this.talking = false;
      this.mouthLevel = 0;

      this.curL = cloneEye(LOOKS.neutral.l);
      this.curR = cloneEye(LOOKS.neutral.r);
      this.gazeX = 0;
      this.gazeY = 0;
      this.pupilX = 0;
      this.pupilY = 0;
      this.pupilTargetX = 0;
      this.pupilTargetY = 0;
      this.saccadeX = 0;
      this.saccadeY = 0;
      this.pan = 0;
      this.tilt = 0;
      this.targetPan = 0;
      this.targetTilt = 0;
      this.pop = 0;

      this.blink = 0;
      this.blinkClosing = false;
      const now = performance.now();
      this.nextBlinkAt = now + 2400;
      this.nextSaccadeAt = now + 2200;
      this.nextPupilAt = now + 900;
      this.lastFrame = now;
      this.rafId = null;
    }

    setTheme(theme) {
      this.theme = theme;
    }

    setEmotion(name) {
      const key = String(name || "neutral").toLowerCase();
      if (LOOKS[key]) {
        if (key !== this.emotion) {
          this.pop = 1.0; // lively pop overshoot like firmware/src/face.cpp
        }
        this.emotion = key;
      }
    }

    setAsleep(on) {
      const next = Boolean(on);
      if (this.asleep && !next) this.pop = 1.0;
      this.asleep = next;
    }

    setPose(panDeg, tiltDeg) {
      if (typeof panDeg === "number" && Number.isFinite(panDeg)) {
        this.targetPan = Math.max(-45, Math.min(45, panDeg));
      }
      if (typeof tiltDeg === "number" && Number.isFinite(tiltDeg)) {
        this.targetTilt = Math.max(-35, Math.min(35, tiltDeg));
      }
    }

    applyChoreography(payload) {
      if (!payload || typeof payload !== "object") return;
      if (payload.emo) this.setEmotion(payload.emo);
      if (typeof payload.asleep === "boolean") this.setAsleep(payload.asleep);
      this.setPose(payload.pan, payload.tilt);
    }

    setTalking(on, level) {
      this.talking = Boolean(on);
      this.mouthLevel = typeof level === "number" ? Math.max(0, Math.min(1, level)) : (on ? 0.45 : 0);
    }

    triggerBlink() {
      this.blinkClosing = true;
    }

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
      if (this.rafId !== null) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
    }

    step(now) {
      const dt = Math.min(0.05, Math.max(0.001, (now - this.lastFrame) / 1000));
      this.lastFrame = now;
      const f = 1 - Math.exp(-11 * dt);

      const look = LOOKS[this.emotion] || LOOKS.neutral;
      if (this.asleep) {
        morphEye(this.curL, eye(68, 7, 3), f);
        morphEye(this.curR, eye(68, 7, 3), f);
      } else {
        morphEye(this.curL, look.l, f);
        morphEye(this.curR, look.r, f);
      }

      this.pop = Math.max(0, this.pop - dt * 4.5);
      this.pan = lerp(this.pan, this.targetPan, 1 - Math.exp(-8 * dt));
      this.tilt = lerp(this.tilt, this.targetTilt, 1 - Math.exp(-8 * dt));

      // Natural blinking
      if (!this.asleep && now >= this.nextBlinkAt && !this.blinkClosing && this.blink < 0.01) {
        this.blinkClosing = true;
        this.nextBlinkAt = now + 2400 + Math.random() * 4000;
      }
      if (this.blinkClosing) {
        this.blink += dt * 13;
        if (this.blink >= 1) {
          this.blink = 1;
          this.blinkClosing = false;
        }
      } else if (this.blink > 0) {
        this.blink = Math.max(0, this.blink - dt * 10);
      }

      // Whole-eye glances
      if (!this.asleep && now >= this.nextSaccadeAt) {
        this.saccadeX = Math.random() < 0.45 ? 0 : (Math.random() - 0.5) * 14;
        this.saccadeY = Math.random() < 0.45 ? 0 : (Math.random() - 0.5) * 8;
        this.nextSaccadeAt = now + 2000 + Math.random() * 3500;
      }
      this.gazeX = lerp(this.gazeX, look.gx + (this.asleep ? 0 : this.saccadeX), f * 0.65);
      this.gazeY = lerp(this.gazeY, look.gy + (this.asleep ? 0 : this.saccadeY), f * 0.65);

      // Lively pupil darts (like firmware/src/face.cpp glint pupils)
      if (!this.asleep && now >= this.nextPupilAt) {
        this.pupilTargetX = Math.random() < 0.35 ? 0 : (Math.random() - 0.5) * 2.0;
        this.pupilTargetY = Math.random() < 0.35 ? 0 : (Math.random() - 0.5) * 1.4;
        this.nextPupilAt = now + 800 + Math.random() * 1900;
      }
      this.pupilX = lerp(this.pupilX, this.asleep ? 0 : this.pupilTargetX, 1 - Math.exp(-14 * dt));
      this.pupilY = lerp(this.pupilY, this.asleep ? 0 : this.pupilTargetY, 1 - Math.exp(-14 * dt));
    }

    render(now) {
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      const isMirror = this.theme === "mirror";

      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = isMirror ? "#000000" : "#070A0F";
      ctx.fillRect(0, 0, w, h);

      const eyeColor = "#FFFFFF";
      const accentColor = "#FFB84D";
      const bgCut = isMirror ? "#000000" : "#070A0F";

      const look = LOOKS[this.emotion] || LOOKS.neutral;
      const fx = look.fx || [];
      const shakeX = !this.asleep && fx.includes("shake") ? Math.sin(now * 0.055) * 4.5 : 0;
      const wobbleX = !this.asleep && fx.includes("wobble") ? Math.sin(now * 0.005) * 5.0 : 0;
      const bounceY = !this.asleep && fx.includes("bounce") ? -Math.abs(Math.sin(now * 0.009)) * 9.0 : 0;
      const breathY = this.asleep ? Math.sin(now * 0.0022) * 3.5 : 0;

      // Subtle expressive pulse in the eyes when speaking (no resting mouth!)
      const talkScale = !this.asleep && this.talking ? 1 + this.mouthLevel * 0.08 : 1;
      const popScale = 1 + Math.sin(this.pop * Math.PI) * (look.pop || 0.12);
      const scale = talkScale * popScale;

      const cx = w / 2 + this.pan * 0.75 + this.gazeX * 0.65 + shakeX + wobbleX;
      const cy = h * 0.50 - this.tilt * 0.65 + this.gazeY * 0.55 + bounceY + breathY;
      const halfGap = 58;

      this._drawEye(ctx, this.curL, cx - halfGap, cy + this.curL.dy, 1, scale, eyeColor, bgCut);
      this._drawEye(ctx, this.curR, cx + halfGap, cy + this.curR.dy, -1, scale, eyeColor, bgCut);

      if (this.asleep) {
        this._drawZeds(ctx, cx + 96, cy - 28, accentColor, now);
      } else {
        fx.forEach((name) => this._drawFlourish(ctx, name, cx, cy, accentColor, now));
      }
    }

    _drawEye(ctx, e, cx, cy, innerDir, scale, fillColor, bgCut) {
      const hScale = this.asleep ? 1 : Math.max(0.06, 1 - this.blink * 0.94);
      const ew = e.w * scale;
      const eh = Math.max(5, e.h * scale * hScale);
      const r = Math.min(e.r * scale, ew / 2, eh / 2);

      ctx.save();
      ctx.beginPath();
      ctx.roundRect(cx - ew / 2, cy - eh / 2, ew, eh, r);
      ctx.fillStyle = fillColor;
      ctx.fill();
      ctx.clip();

      // Upper lid droop (sleepy / skeptical / thinking)
      if (e.lid > 0.5 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.fillRect(cx - ew / 2 - 2, cy - eh / 2 - 2, ew + 4, e.lid * scale * hScale);
      }

      // Slanted top brow (angry > 0 dips inner corner, sad < 0 dips outer corner)
      if (Math.abs(e.slant) > 0.5 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        const topY = cy - eh / 2 - 2;
        const leftX = cx - ew / 2 - 2;
        const rightX = cx + ew / 2 + 2;
        const innerCut = e.slant > 0 ? e.slant * scale * hScale : 0;
        const outerCut = e.slant < 0 ? -e.slant * scale * hScale : 0;
        const cutL = innerDir > 0 ? outerCut : innerCut;
        const cutR = innerDir > 0 ? innerCut : outerCut;
        ctx.moveTo(leftX, topY);
        ctx.lineTo(rightX, topY);
        ctx.lineTo(rightX, topY + cutR);
        ctx.lineTo(leftX, topY + cutL);
        ctx.closePath();
        ctx.fill();
      }

      // Happy lower crescent cheek
      if (e.cheek > 1 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        ctx.ellipse(cx, cy + eh / 2 + 16 - e.cheek * scale * 0.36, ew * 0.64, e.cheek * scale * 0.85, 0, 0, Math.PI * 2);
        ctx.fill();
      }

      // Expressive darting pupil with crisp catchlight glint (rocky.json glint: true)
      if (!this.asleep && eh > 24 && e.cheek < 30) {
        const px = cx + this.pupilX * (ew * 0.14) + this.gazeX * 0.25;
        const py = cy + this.pupilY * (eh * 0.14) + this.gazeY * 0.25 + e.lid * 0.2;
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        ctx.arc(px, py, 9.5 * scale, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = fillColor;
        ctx.beginPath();
        ctx.arc(px - 3.2 * scale, py - 3.2 * scale, 3.2 * scale, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    _drawZeds(ctx, x, y, color, now) {
      ctx.save();
      ctx.fillStyle = color;
      ctx.font = "600 20px ui-monospace, SFMono-Regular, Menlo, monospace";
      for (let i = 0; i < 3; i++) {
        const p = ((now * 0.0005) + i * 0.33) % 1;
        ctx.globalAlpha = Math.sin(p * Math.PI) * 0.9;
        ctx.fillText("z", x + p * 20, y - p * 38);
      }
      ctx.restore();
    }

    _drawFlourish(ctx, fx, cx, cy, color, now) {
      ctx.save();
      ctx.fillStyle = color;
      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      ctx.lineCap = "round";
      if (fx === "dots") {
        const active = Math.floor(now / 300) % 4;
        for (let i = 0; i < 3; i++) {
          ctx.globalAlpha = i < active ? 1 : 0.22;
          ctx.beginPath();
          ctx.arc(cx + 104 + i * 13, cy - 44, 4, 0, Math.PI * 2);
          ctx.fill();
        }
      } else if (fx === "question") {
        ctx.font = "700 30px system-ui, sans-serif";
        ctx.fillText("?", cx + 104, cy - 34 + Math.sin(now * 0.006) * 5);
      } else if (fx === "pop") {
        ctx.font = "700 30px system-ui, sans-serif";
        ctx.fillText("!", cx + 106, cy - 38);
      } else if (fx === "sparkle") {
        const s = 6 + Math.sin(now * 0.012) * 2.5;
        ctx.beginPath();
        ctx.moveTo(cx + 110, cy - 44 - s);
        ctx.lineTo(cx + 110, cy - 44 + s);
        ctx.moveTo(cx + 110 - s, cy - 44);
        ctx.lineTo(cx + 110 + s, cy - 44);
        ctx.stroke();
      } else if (fx === "steam") {
        const p = (now * 0.004) % 1;
        ctx.globalAlpha = 1 - p;
        for (const side of [-1, 1]) {
          ctx.beginPath();
          ctx.moveTo(cx + side * 96, cy - 34 - p * 12);
          ctx.lineTo(cx + side * 104, cy - 44 - p * 16);
          ctx.stroke();
        }
      } else if (fx === "hearts") {
        ctx.font = "700 24px system-ui, sans-serif";
        ctx.fillText("♥", cx + 104, cy - 32 - Math.sin(now * 0.005) * 6);
      } else if (fx === "blush") {
        ctx.globalAlpha = 0.55;
        ctx.fillRect(cx - 102, cy + 36, 18, 4);
        ctx.fillRect(cx + 84, cy + 36, 18, 4);
      } else if (fx === "tear") {
        const drop = (now * 0.032) % 28;
        ctx.beginPath();
        ctx.arc(cx + 80, cy + 28 + drop, 4, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }
  }

  global.COMPANION_EMOTIONS = EMOTIONS;
  global.CompanionFace = CompanionFace;
})(window);
