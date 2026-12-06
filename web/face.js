/**
 * Shared 12-expression vector face renderer (Canvas 2D) for Magic Mirror & Home Dashboard.
 * Expressions: neutral, happy, sad, angry, surprised, sleepy, thinking,
 *              curious, skeptical, excited, love, confused (+ blinking & asleep).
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

  // Parametric eye shapes matching firmware/src/face.cpp semantics
  const LOOKS = {
    neutral:   { l: { w: 58, h: 58, r: 22, slant: 0, lid: 0, cheek: 0, dy: 0 },   r: { w: 58, h: 58, r: 22, slant: 0, lid: 0, cheek: 0, dy: 0 },   gx: 0,   gy: 0,   smile: 0.15, fx: "" },
    happy:     { l: { w: 62, h: 60, r: 24, slant: 0, lid: 0, cheek: 28, dy: 0 },  r: { w: 62, h: 60, r: 24, slant: 0, lid: 0, cheek: 28, dy: 0 },  gx: 0,   gy: -2,  smile: 0.9,  fx: "blush" },
    sad:       { l: { w: 54, h: 46, r: 18, slant: -14, lid: 6, cheek: 0, dy: 4 }, r: { w: 54, h: 46, r: 18, slant: -14, lid: 6, cheek: 0, dy: 4 }, gx: 0,   gy: 6,   smile: -0.7, fx: "tear" },
    angry:     { l: { w: 58, h: 42, r: 14, slant: 18, lid: 4, cheek: 0, dy: 0 },  r: { w: 58, h: 42, r: 14, slant: 18, lid: 4, cheek: 0, dy: 0 },  gx: 0,   gy: 0,   smile: -0.5, fx: "shake" },
    surprised: { l: { w: 66, h: 74, r: 32, slant: 0, lid: 0, cheek: 0, dy: -2 },  r: { w: 66, h: 74, r: 32, slant: 0, lid: 0, cheek: 0, dy: -2 },  gx: 0,   gy: -4,  smile: 0.0,  fx: "pop" },
    sleepy:    { l: { w: 58, h: 44, r: 18, slant: 0, lid: 24, cheek: 0, dy: 4 },  r: { w: 58, h: 44, r: 18, slant: 0, lid: 24, cheek: 0, dy: 4 },  gx: 0,   gy: 4,   smile: 0.0,  fx: "" },
    thinking:  { l: { w: 52, h: 50, r: 18, slant: 0, lid: 10, cheek: 0, dy: 0 },  r: { w: 52, h: 50, r: 18, slant: 0, lid: 10, cheek: 0, dy: 0 },  gx: 12,  gy: -10, smile: -0.1, fx: "dots" },
    curious:   { l: { w: 50, h: 50, r: 18, slant: 0, lid: 0, cheek: 0, dy: 2 },   r: { w: 66, h: 68, r: 26, slant: 0, lid: 0, cheek: 0, dy: -4 },  gx: -8,  gy: -5,  smile: 0.25, fx: "" },
    skeptical: { l: { w: 58, h: 62, r: 20, slant: -6, lid: 0, cheek: 0, dy: 0 },  r: { w: 58, h: 54, r: 18, slant: 0, lid: 28, cheek: 0, dy: 2 },  gx: 8,   gy: 0,   smile: -0.2, fx: "" },
    excited:   { l: { w: 66, h: 68, r: 28, slant: 0, lid: 0, cheek: 18, dy: -2 }, r: { w: 66, h: 68, r: 28, slant: 0, lid: 0, cheek: 18, dy: -2 }, gx: 0,   gy: -3,  smile: 1.0,  fx: "sparkle" },
    love:      { l: { w: 62, h: 58, r: 24, slant: 0, lid: 0, cheek: 22, dy: 0 },  r: { w: 62, h: 58, r: 24, slant: 0, lid: 0, cheek: 22, dy: 0 },  gx: 0,   gy: 0,   smile: 0.85, fx: "hearts" },
    confused:  { l: { w: 56, h: 62, r: 20, slant: -8, lid: 0, cheek: 0, dy: -2 }, r: { w: 48, h: 42, r: 16, slant: 8, lid: 0, cheek: 0, dy: 6 },   gx: 4,   gy: 2,   smile: -0.25, fx: "question" },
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
      this.saccadeX = 0;
      this.saccadeY = 0;
      this.pan = 0;
      this.tilt = 0;
      this.targetPan = 0;
      this.targetTilt = 0;
      this.smile = LOOKS.neutral.smile;

      this.blink = 0;
      this.blinkClosing = false;
      this.nextBlinkAt = performance.now() + 2500;
      this.nextSaccadeAt = performance.now() + 2000;
      this.lastFrame = performance.now();
      this.rafId = null;
    }

    setTheme(theme) {
      this.theme = theme;
    }

    setEmotion(name) {
      const key = String(name || "neutral").toLowerCase();
      if (LOOKS[key]) {
        this.emotion = key;
      }
    }

    setAsleep(on) {
      this.asleep = Boolean(on);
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
      this.mouthLevel = typeof level === "number" ? Math.max(0, Math.min(1, level)) : (on ? 0.5 : 0);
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
      const f = 1 - Math.exp(-10 * dt);

      const look = LOOKS[this.emotion] || LOOKS.neutral;
      if (this.asleep) {
        const closed = { w: 54, h: 6, r: 3, slant: 0, lid: 0, cheek: 0, dy: 4 };
        morphEye(this.curL, closed, f);
        morphEye(this.curR, closed, f);
      } else {
        morphEye(this.curL, look.l, f);
        morphEye(this.curR, look.r, f);
      }

      this.smile = lerp(this.smile, look.smile, f);
      this.pan = lerp(this.pan, this.targetPan, 1 - Math.exp(-7 * dt));
      this.tilt = lerp(this.tilt, this.targetTilt, 1 - Math.exp(-7 * dt));

      // Blinking
      if (!this.asleep && now >= this.nextBlinkAt && !this.blinkClosing && this.blink < 0.01) {
        this.blinkClosing = true;
        this.nextBlinkAt = now + 2600 + Math.random() * 4200;
      }
      if (this.blinkClosing) {
        this.blink += dt * 11;
        if (this.blink >= 1) {
          this.blink = 1;
          this.blinkClosing = false;
        }
      } else if (this.blink > 0) {
        this.blink = Math.max(0, this.blink - dt * 9);
      }

      // Subtle gaze saccades
      if (!this.asleep && now >= this.nextSaccadeAt) {
        this.saccadeX = (Math.random() - 0.5) * 10;
        this.saccadeY = (Math.random() - 0.5) * 6;
        this.nextSaccadeAt = now + 1800 + Math.random() * 3400;
      }
      this.gazeX = lerp(this.gazeX, look.gx + (this.asleep ? 0 : this.saccadeX), f * 0.7);
      this.gazeY = lerp(this.gazeY, look.gy + (this.asleep ? 0 : this.saccadeY), f * 0.7);
    }

    render(now) {
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      const isMirror = this.theme === "mirror";

      ctx.clearRect(0, 0, w, h);
      if (isMirror) {
        ctx.fillStyle = "#000000";
        ctx.fillRect(0, 0, w, h);
      }

      const eyeColor = isMirror ? "#FFFFFF" : "#F5F7FA";
      const accentColor = isMirror ? "#FFB84D" : "#FFB84D";
      const bgCut = isMirror ? "#000000" : "#0F141B";

      const look = LOOKS[this.emotion] || LOOKS.neutral;
      const shakeX = look.fx === "shake" && !this.asleep ? Math.sin(now * 0.05) * 3.5 : 0;
      const bounceY = look.fx === "sparkle" && !this.asleep ? Math.sin(now * 0.01) * 4 : 0;
      const breathY = this.asleep ? Math.sin(now * 0.002) * 3 : 0;

      const cx = w / 2 + this.pan * 0.65 + this.gazeX * 0.6 + shakeX;
      const cy = h * 0.44 - this.tilt * 0.55 + this.gazeY * 0.5 + bounceY + breathY;
      const gap = 48;

      this._drawEye(ctx, this.curL, cx - gap, cy + this.curL.dy, 1, eyeColor, bgCut);
      this._drawEye(ctx, this.curR, cx + gap, cy + this.curR.dy, -1, eyeColor, bgCut);

      // Mouth
      this._drawMouth(ctx, cx, cy + 54, accentColor, now);

      // Flourishes
      if (this.asleep) {
        this._drawZeds(ctx, cx + 82, cy - 34, accentColor, now);
      } else {
        this._drawFlourish(ctx, look.fx, cx, cy, accentColor, now);
      }
    }

    _drawEye(ctx, e, cx, cy, innerDir, fillColor, bgCut) {
      const hScale = this.asleep ? 1 : Math.max(0.08, 1 - this.blink * 0.92);
      const eh = Math.max(4, e.h * hScale);
      const ew = e.w;
      const r = Math.min(e.r, ew / 2, eh / 2);

      ctx.save();
      ctx.beginPath();
      ctx.roundRect(cx - ew / 2, cy - eh / 2, ew, eh, r);
      ctx.fillStyle = fillColor;
      ctx.fill();

      // Clip mask inside eye for lids, cheeks, slant & pupil glint
      ctx.clip();

      // Upper lid droop
      if (e.lid > 0.5 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.fillRect(cx - ew / 2 - 2, cy - eh / 2 - 2, ew + 4, e.lid * hScale);
      }

      // Slanted top brow (angry > 0 dips inner corner, sad < 0 dips outer corner)
      if (Math.abs(e.slant) > 0.5 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        const topY = cy - eh / 2 - 2;
        const leftX = cx - ew / 2 - 2;
        const rightX = cx + ew / 2 + 2;
        const innerCut = e.slant > 0 ? e.slant * hScale : 0;
        const outerCut = e.slant < 0 ? -e.slant * hScale : 0;
        const cutL = innerDir > 0 ? outerCut : innerCut;
        const cutR = innerDir > 0 ? innerCut : outerCut;
        ctx.moveTo(leftX, topY);
        ctx.lineTo(rightX, topY);
        ctx.lineTo(rightX, topY + cutR);
        ctx.lineTo(leftX, topY + cutL);
        ctx.closePath();
        ctx.fill();
      }

      // Happy lower cheek arc
      if (e.cheek > 1 && !this.asleep) {
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        ctx.ellipse(cx, cy + eh / 2 + 12 - e.cheek * 0.35, ew * 0.62, e.cheek * 0.8, 0, 0, Math.PI * 2);
        ctx.fill();
      }

      // Subtle pupil glint
      if (!this.asleep && eh > 18) {
        ctx.fillStyle = bgCut;
        ctx.beginPath();
        ctx.arc(cx + this.gazeX * 0.35, cy + this.gazeY * 0.35, 6.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = fillColor;
        ctx.beginPath();
        ctx.arc(cx + this.gazeX * 0.35 - 2.2, cy + this.gazeY * 0.35 - 2.2, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    _drawMouth(ctx, cx, cy, color, now) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = 4;
      ctx.lineCap = "round";

      if (this.talking && !this.asleep) {
        const pulse = 0.5 + 0.5 * Math.sin(now * 0.025);
        const openH = 6 + (this.mouthLevel * 18 + pulse * 6);
        ctx.beginPath();
        ctx.roundRect(cx - 18, cy - openH / 2, 36, openH, openH / 2);
        ctx.fill();
      } else {
        const curve = this.asleep ? 0 : this.smile * 14;
        ctx.beginPath();
        ctx.moveTo(cx - 18, cy);
        ctx.quadraticCurveTo(cx, cy + curve, cx + 18, cy);
        ctx.stroke();
      }
      ctx.restore();
    }

    _drawZeds(ctx, x, y, color, now) {
      ctx.save();
      ctx.fillStyle = color;
      ctx.font = "600 18px ui-monospace, SFMono-Regular, Menlo, monospace";
      for (let i = 0; i < 3; i++) {
        const p = ((now * 0.0005) + i * 0.33) % 1;
        ctx.globalAlpha = Math.sin(p * Math.PI) * 0.85;
        ctx.fillText("z", x + p * 18, y - p * 34);
      }
      ctx.restore();
    }

    _drawFlourish(ctx, fx, cx, cy, color, now) {
      if (!fx) return;
      ctx.save();
      ctx.fillStyle = color;
      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      if (fx === "dots") {
        const active = Math.floor(now / 300) % 4;
        for (let i = 0; i < 3; i++) {
          ctx.globalAlpha = i < active ? 1 : 0.25;
          ctx.beginPath();
          ctx.arc(cx + 88 + i * 12, cy - 38, 3.5, 0, Math.PI * 2);
          ctx.fill();
        }
      } else if (fx === "question") {
        ctx.font = "700 26px system-ui, sans-serif";
        ctx.fillText("?", cx + 88, cy - 28 + Math.sin(now * 0.006) * 4);
      } else if (fx === "pop") {
        ctx.font = "700 26px system-ui, sans-serif";
        ctx.fillText("!", cx + 90, cy - 30);
      } else if (fx === "sparkle") {
        const s = 5 + Math.sin(now * 0.012) * 2;
        ctx.beginPath();
        ctx.moveTo(cx + 96, cy - 36 - s);
        ctx.lineTo(cx + 96, cy - 36 + s);
        ctx.moveTo(cx + 96 - s, cy - 36);
        ctx.lineTo(cx + 96 + s, cy - 36);
        ctx.stroke();
      } else if (fx === "hearts") {
        ctx.font = "700 22px system-ui, sans-serif";
        ctx.fillText("♥", cx + 88, cy - 28 - (Math.sin(now * 0.005) * 5));
      } else if (fx === "blush") {
        ctx.globalAlpha = 0.5;
        ctx.fillRect(cx - 88, cy + 28, 16, 4);
        ctx.fillRect(cx + 72, cy + 28, 16, 4);
      } else if (fx === "tear") {
        const drop = (now * 0.03) % 24;
        ctx.beginPath();
        ctx.arc(cx + 66, cy + 24 + drop, 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }
  }

  global.COMPANION_EMOTIONS = EMOTIONS;
  global.CompanionFace = CompanionFace;
})(window);
