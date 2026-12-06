/**
 * Shared Whole-Home Companion Web Client (?mode=mirror and ?mode=dashboard).
 * Connects to the Hub WebSocket using Section 4 JSON envelopes and renders live
 * choreography, reflexes, timers, tasks, smart-home toggles, and transcripts.
 */
(function () {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  // /mirror?room=hallway (served by the brain on its robot port) or /?mode=mirror
  const wantMirror = (params.get("mode") || "").toLowerCase() === "mirror"
    || (!params.get("mode") && window.location.pathname.replace(/\/+$/, "") === "/mirror");
  const mode = wantMirror ? "mirror" : "dashboard";
  const roomId = (params.get("room") || localStorage.getItem("companion_room") || "office").trim();
  const wsPort = params.get("ws_port") || "8765";
  const wsUrl = params.get("ws") || `ws://${window.location.hostname || "127.0.0.1"}:${wsPort}`;

  let token = params.get("token") || localStorage.getItem("companion_token") || "";
  if (params.get("token")) {
    localStorage.setItem("companion_token", token);
  }

  document.body.classList.add(mode === "mirror" ? "mode-mirror" : "mode-dashboard");

  const canvas = document.getElementById(mode === "mirror" ? "mirror-face" : "dash-face");
  const face = new window.CompanionFace(canvas, { theme: mode });
  face.start();

  const state = {
    connected: false,
    activeRoom: roomId,
    rooms: [],
    timers: [],
    tasks: [],
    reminders: [],
    calendar: [],
    weather: null,
    saidAt: 0,
    presence: {},
    transcript: [],
    lastHeard: "",
    lastSaid: "",
    completedRecent: 0,
    pan: 0,
    tilt: 0,
  };

  function renderPose() {
    const poseEl = document.getElementById("pose-readout");
    if (poseEl) {
      poseEl.textContent = `Head Pose · Pan: ${Math.round(state.pan)}° · Tilt: ${Math.round(state.tilt)}° · Emotion: ${face.emotion}`;
    }
    const stage = document.getElementById("dash-face-stage");
    if (stage) {
      const rx = Math.max(-25, Math.min(25, state.tilt * 0.45));
      const ry = Math.max(-35, Math.min(35, state.pan * 0.45));
      stage.style.transform = `perspective(520px) rotateX(${rx}deg) rotateY(${ry}deg)`;
    }
  }

  let ws = null;
  let reconnectTimer = null;

  // ── His voice on this screen (the mirror): 16 kHz PCM frames from the brain, played with WebAudio ──
  // speak_begin, then binary frames (one 0x01 byte, then 16-bit little-endian samples), then speak_end; we answer
  // speak_done once the last of it has played. abort_audio (he was interrupted) stops it at once.
  const voice = {
    ctx: null,
    analyser: null,
    next: 0,
    sources: [],
    rate: 16000,
    playing: false,
    ending: false,
    quietSince: 0,

    context() {
      if (!this.ctx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        this.ctx = new AC();
        this.analyser = this.ctx.createAnalyser();
        this.analyser.fftSize = 512;
        this.analyser.connect(this.ctx.destination);
      }
      if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
      return this.ctx;
    },

    begin(rate) {
      this.stop();
      this.rate = rate || 16000;
      this.playing = true;
      this.ending = false;
      const c = this.context();
      if (c) this.next = c.currentTime + 0.15;
      soundPrompt();
      music.duck();
    },

    push(buf) {
      const c = this.context();
      if (!c || !this.playing) return;
      const n = (buf.byteLength - 1) >> 1;
      if (n <= 0) return;
      const view = new DataView(buf, 1);
      const samples = new Float32Array(n);
      for (let i = 0; i < n; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
      const ab = c.createBuffer(1, n, this.rate);
      ab.copyToChannel(samples, 0);
      const src = c.createBufferSource();
      src.buffer = ab;
      src.connect(this.analyser);
      const at = Math.max(this.next, c.currentTime + 0.05);
      src.start(at);
      this.next = at + ab.duration;
      this.sources.push(src);
      src.onended = () => {
        this.sources = this.sources.filter((x) => x !== src);
        if (this.ending && !this.sources.length) this.finish();
      };
    },

    end() {
      this.ending = true;
      if (!this.sources.length) this.finish();
    },

    finish() {
      if (!this.playing) return;
      this.playing = false;
      this.ending = false;
      face.setTalking(false, 0);
      this.quietSince = performance.now();
      music.duck();
      sendEnvelope("speak_done", {});
    },

    stop() {
      this.sources.forEach((src) => {
        try { src.stop(); } catch (_) { /* already stopped */ }
      });
      this.sources = [];
      this.playing = false;
      this.ending = false;
      face.setTalking(false, 0);
      music.duck();
    },
  };

  // ── Its ears (the mirror, or a dashboard with ?mic=1): the microphone, sent to the brain like the robot's ──
  // 100 ms frames of 16 kHz 16-bit mono after one 0x01 byte. Nothing goes out while this screen is talking (nor
  // for a moment after, while the room rings); the brain mutes every mic while he talks anywhere, too.
  const wantMic = mode === "mirror" ? params.get("mic") !== "0" : params.get("mic") === "1";
  const MIC_WORKLET = `
    class RockyMic extends AudioWorkletProcessor {
      constructor() {
        super();
        this.step = sampleRate / 16000;   // the context's own rate, averaged down to 16 kHz
        this.pos = 0; this.acc = 0; this.n = 0;
        this.out = new Int16Array(1600); this.len = 0;
      }
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (!ch) return true;
        for (let i = 0; i < ch.length; i++) {
          this.acc += ch[i]; this.n++; this.pos += 1;
          if (this.pos < this.step) continue;
          this.pos -= this.step;
          const v = Math.max(-1, Math.min(1, this.acc / this.n));
          this.acc = 0; this.n = 0;
          this.out[this.len++] = Math.round(v * 32767);
          if (this.len === this.out.length) { this.port.postMessage(this.out.buffer.slice(0)); this.len = 0; }
        }
        return true;
      }
    }
    registerProcessor("rocky-mic", RockyMic);`;

  const mic = {
    ctx: null,
    state: "off",   // off · asking · on · denied · unavailable
    sent: 0,

    async start() {
      if (this.state !== "off") return;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.AudioWorkletNode) {
        // Browsers only allow a microphone on https or localhost: a kiosk is started to trust the brain (README).
        this.state = "unavailable";
        console.warn("No microphone here: this page needs https, localhost, or the kiosk flag from the README.");
        renderMic();
        return;
      }
      this.state = "asking";
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        });
        const AC = window.AudioContext || window.webkitAudioContext;
        this.ctx = new AC();
        const url = URL.createObjectURL(new Blob([MIC_WORKLET], { type: "application/javascript" }));
        await this.ctx.audioWorklet.addModule(url);
        URL.revokeObjectURL(url);
        const node = new AudioWorkletNode(this.ctx, "rocky-mic");
        const silent = this.ctx.createGain();
        silent.gain.value = 0;   // the graph has to reach the speakers to run; nothing is heard
        this.ctx.createMediaStreamSource(stream).connect(node);
        node.connect(silent).connect(this.ctx.destination);
        node.port.onmessage = (ev) => this.send(ev.data);
        if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
        this.state = "on";
      } catch (err) {
        this.state = "denied";
        console.warn("Microphone refused:", err);
      }
      renderMic();
    },

    send(pcm) {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      if (voice.playing || performance.now() - voice.quietSince < 400) return;
      const frame = new Uint8Array(pcm.byteLength + 1);
      frame[0] = 0x01;
      frame.set(new Uint8Array(pcm), 1);
      ws.send(frame);
      this.sent++;
    },
  };

  function renderMic() {
    document.body.dataset.mic = mic.state;
    const label = document.getElementById("ws-status");
    if (label) label.title = `microphone: ${mic.state}`;
  }

  // ── Music and sleep sounds here (brain/sound.py): radio by its URL, sleep sounds as 0x04 frames like his voice.
  // Quieter while he talks on this screen.
  const music = {
    audio: null,          // <audio> for a radio stream
    gain: null,           // WebAudio gain for sleep sounds
    next: 0,
    rate: 16000,
    level: 0.6,
    now: null,

    play(p) {
      this.stop();
      this.now = p;
      this.level = typeof p.volume === "number" ? p.volume : this.level;
      if (p.url) {
        this.audio = new Audio(p.url);
        this.audio.volume = this.target();
        this.audio.play().catch((err) => { console.warn("radio:", err); soundPrompt(); });
      } else {
        const c = voice.context();
        if (!c) return;
        this.rate = p.rate || 16000;
        this.gain = c.createGain();
        this.gain.gain.value = this.target();
        this.gain.connect(c.destination);
        this.next = c.currentTime + 0.2;
      }
      renderNowPlaying();
    },

    push(buf) {
      const c = voice.ctx;
      if (!c || !this.gain) return;
      const n = (buf.byteLength - 1) >> 1;
      if (n <= 0) return;
      const view = new DataView(buf, 1);
      const samples = new Float32Array(n);
      for (let i = 0; i < n; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
      const ab = c.createBuffer(1, n, this.rate);
      ab.copyToChannel(samples, 0);
      const src = c.createBufferSource();
      src.buffer = ab;
      src.connect(this.gain);
      const at = Math.max(this.next, c.currentTime + 0.05);
      src.start(at);
      this.next = at + ab.duration;
    },

    target() {
      return voice.playing ? this.level * 0.25 : this.level;   // ducked under his voice
    },

    duck() {
      const v = this.target();
      if (this.audio) this.audio.volume = v;
      if (this.gain && voice.ctx) this.gain.gain.setTargetAtTime(v, voice.ctx.currentTime, 0.15);
    },

    setVolume(v) {
      this.level = v;
      this.duck();
    },

    stop() {
      if (this.audio) {
        this.audio.pause();
        this.audio.removeAttribute("src");
        this.audio.load();
        this.audio = null;
      }
      if (this.gain) {
        try { this.gain.disconnect(); } catch (_) { /* gone */ }
        this.gain = null;
      }
      this.now = null;
      renderNowPlaying();
    },
  };

  function renderNowPlaying() {
    const el = document.getElementById("now-playing");
    if (!el) return;
    el.hidden = !music.now;
    el.textContent = music.now ? `♪ ${music.now.title}${music.now.kind === "sleep" ? " sounds" : ""}` : "";
  }

  // His eyes move with his voice: the loudness of what's playing, the way the robot's face does.
  const levelBuf = new Float32Array(512);
  (function followVoice() {
    if (voice.playing && voice.analyser) {
      voice.analyser.getFloatTimeDomainData(levelBuf);
      let sum = 0;
      for (let i = 0; i < levelBuf.length; i++) sum += levelBuf[i] * levelBuf[i];
      const rms = Math.sqrt(sum / levelBuf.length);
      face.setTalking(rms > 0.004, Math.min(1, rms * 3.5));
    }
    requestAnimationFrame(followVoice);
  })();

  // A browser won't play sound until someone has touched the page (a kiosk can be started to allow it: see the
  // README). Until then, a small note on the mirror; any tap turns sound on.
  function soundPrompt() {
    const c = voice.context();
    let note = document.getElementById("sound-prompt");
    const blocked = c && c.state !== "running";
    if (!blocked) {
      if (note) note.remove();
      return;
    }
    if (!note) {
      note = document.createElement("button");
      note.id = "sound-prompt";
      note.className = "sound-prompt";
      note.textContent = "Tap to let Rocky talk here";
      document.body.appendChild(note);
    }
  }
  document.addEventListener("pointerdown", () => {
    const c = voice.context();
    if (c) c.resume().then(soundPrompt).catch(() => {});
    if (mic.ctx && mic.ctx.state === "suspended") mic.ctx.resume().catch(() => {});
  });

  function envelope(type, payload) {
    return JSON.stringify({
      type,
      room_id: roomId,
      ts: Date.now() / 1000,
      payload: payload || {},
    });
  }

  function sendEnvelope(type, payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(envelope(type, payload));
      return true;
    }
    return false;
  }

  function setStatus(online, note) {
    state.connected = online;
    const dot = document.getElementById("ws-dot");
    const label = document.getElementById("ws-status");
    if (dot) dot.classList.toggle("online", online);
    if (label) label.textContent = note || (online ? `Connected (${roomId})` : "Offline");
    const banner = document.getElementById("auth-banner");
    if (banner) banner.classList.toggle("visible", !online && !token);
  }

  function connect() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (!token) {
      setStatus(false, "Enter ROBOT_TOKEN to connect");
      return;
    }
    try {
      ws = new WebSocket(wsUrl);
    } catch (err) {
      setStatus(false, "WS error");
      scheduleReconnect();
      return;
    }

    ws.addEventListener("open", () => {
      setStatus(true, `Connected · room=${roomId}`);
      const deviceType = mode === "mirror" ? "magic_mirror" : "dashboard";
      // The mirror talks; a dashboard only with ?speaker=1 (otherwise the robot answers for it).
      const caps = mode === "mirror" ? ["display", "speaker"] : ["display", "touch", "mic"];
      if (mode !== "mirror" && params.get("speaker") === "1") caps.push("speaker");
      if (wantMic && !caps.includes("mic")) caps.push("mic");
      sendEnvelope("register", {
        token,
        device_type: deviceType,
        capabilities: caps,
      });
      if (wantMic) mic.start();
    });

    ws.binaryType = "arraybuffer";
    ws.addEventListener("message", (ev) => {
      if (typeof ev.data !== "string") {
        const head = new Uint8Array(ev.data, 0, 1)[0];
        if (head === 0x01) voice.push(ev.data);
        else if (head === 0x04) music.push(ev.data);
        return;
      }
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_) {
        return;
      }
      handleHubMessage(msg);
    });

    ws.addEventListener("close", (ev) => {
      const reason = ev.code === 1008 ? "Bad ROBOT_TOKEN" : "Reconnecting...";
      setStatus(false, reason);
      if (ev.code === 1008) {
        const banner = document.getElementById("auth-banner");
        if (banner) banner.classList.add("visible");
      } else {
        scheduleReconnect();
      }
    });

    ws.addEventListener("error", () => {
      setStatus(false, "Connection error");
    });
  }

  function scheduleReconnect() {
    if (reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, 2500);
  }

  function handleHubMessage(msg) {
    const type = msg.type;
    const payload = msg.payload || msg;

    if (type === "choreography") {
      face.applyChoreography(payload);
      if (typeof payload.pan === "number") state.pan = payload.pan;
      if (typeof payload.tilt === "number") state.tilt = payload.tilt;
      if (typeof payload.asleep === "boolean" && (!msg.room_id || msg.room_id === roomId)) {
        document.body.classList.toggle("room-asleep", payload.asleep);
      }
      renderPose();
    } else if (type === "mouth") {
      if (voice.playing) return;   // this screen is talking: its eyes follow its own voice
      const lvl = typeof payload.level === "number" ? payload.level : -1;
      face.setTalking(lvl >= 0, Math.min(1, Math.max(0, lvl * 3.5)));
    } else if (type === "reflex") {
      face.applyChoreography({ emo: payload.emo || "thinking", tilt: payload.tilt || 10, asleep: false });
      if (typeof payload.tilt === "number") state.tilt = payload.tilt;
      document.body.classList.remove("room-asleep");
      renderPose();
    } else if (type === "sound_play") {
      music.play(payload);
    } else if (type === "sound_stop") {
      music.stop();
    } else if (type === "sound_volume") {
      if (typeof payload.volume === "number") music.setVolume(payload.volume);
    } else if (type === "speak_begin") {
      voice.begin(payload.rate);
    } else if (type === "speak_end") {
      voice.end();
    } else if (type === "abort_audio") {
      voice.stop();
      face.setTalking(false, 0);
      if (window.speechSynthesis) window.speechSynthesis.cancel();
    } else if (type === "wake_grant") {
      face.setAsleep(false);
      face.setEmotion("surprised");
      document.body.classList.remove("room-asleep");
    } else if (type === "state_sync") {
      if (payload.active_room) state.activeRoom = payload.active_room;
      if (Array.isArray(payload.rooms)) state.rooms = payload.rooms;
      if (Array.isArray(payload.timers)) state.timers = payload.timers;
      if (Array.isArray(payload.tasks)) state.tasks = payload.tasks;
      if (Array.isArray(payload.reminders)) state.reminders = payload.reminders;
      if (Array.isArray(payload.calendar)) state.calendar = payload.calendar;
      if ("weather" in payload) state.weather = payload.weather || null;
      if (payload.presence && typeof payload.presence === "object") {
        state.presence = payload.presence;
        const mine = payload.presence[roomId];
        if (mine && typeof mine.asleep === "boolean") {
          face.setAsleep(mine.asleep);
          document.body.classList.toggle("room-asleep", mine.asleep);
        }
      }
      if (payload.emotion) face.setEmotion(payload.emotion, false, payload.variant);
      if (typeof payload.completed_recent === "number") state.completedRecent = payload.completed_recent;
      if (payload.last_heard && payload.last_heard !== state.lastHeard) {
        state.lastHeard = payload.last_heard;
        pushTranscript("You", payload.last_heard);
      }
      if (payload.last_said && payload.last_said !== state.lastSaid) {
        state.lastSaid = payload.last_said;
        state.saidAt = Date.now();
        pushTranscript("Rocky", payload.last_said);
      }
      renderState();
    }
  }

  function pushTranscript(who, text) {
    state.transcript.push({ who, text });
    if (state.transcript.length > 30) state.transcript.shift();
  }

  function formatSec(sec) {
    const s = Math.max(0, Math.ceil(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  function renderState() {
    const activeEl = document.getElementById("active-room-badge");
    if (activeEl) activeEl.textContent = `Active: ${state.activeRoom || "—"}`;

    // Mirror: caption, weather, to-do, today
    const caption = document.getElementById("mirror-caption");
    if (caption) caption.textContent = state.lastSaid || "";
    renderWeather();
    renderMirrorList("mirror-priorities", state.tasks.slice(0, 4).map((t) => ({
      text: t.title + (t.list_name && t.list_name !== "tasks" ? ` (${t.list_name})` : ""),
    })), "Nothing on the list");
    const today = state.calendar.map((e) => ({ time: e.all_day ? "All day" : e.time_str, text: e.summary }))
      .concat(state.reminders.map((r) => ({
        time: r.when_str || r.fire_time_str,
        text: r.kind === "alarm" ? "Alarm" : r.title,
      })));
    renderMirrorList("mirror-agenda", today.slice(0, 5), "Nothing scheduled");

    // Dashboard tasks checklist
    const taskList = document.getElementById("dash-tasks");
    if (taskList) {
      taskList.innerHTML = "";
      if (!state.tasks.length) {
        taskList.innerHTML = '<li class="muted">All clear — add a task below.</li>';
      } else {
        state.tasks.forEach((t) => {
          const li = document.createElement("li");
          li.className = "task-item";
          const label = document.createElement("label");
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.addEventListener("change", () => {
            sendEnvelope("task_complete", { title: t.title });
          });
          const span = document.createElement("span");
          span.textContent = `${t.title}` + (t.list_name && t.list_name !== "tasks" ? ` (${t.list_name})` : "");
          label.appendChild(cb);
          label.appendChild(span);
          li.appendChild(label);
          taskList.appendChild(li);
        });
      }
    }

    // Transcript
    const txList = document.getElementById("dash-transcript");
    if (txList) {
      txList.innerHTML = "";
      if (!state.transcript.length) {
        txList.innerHTML = '<li class="muted">Say or type a command to talk to Rocky.</li>';
      } else {
        state.transcript.forEach((line) => {
          const li = document.createElement("li");
          li.className = "transcript-line";
          li.innerHTML = `<span class="who"></span><span class="msg"></span>`;
          li.querySelector(".who").textContent = `${line.who}:`;
          li.querySelector(".msg").textContent = line.text;
          txList.appendChild(li);
        });
        txList.scrollTop = txList.scrollHeight;
      }
    }

    renderTimers();
  }

  function renderMirrorList(id, items, empty) {
    const el = document.getElementById(id);
    if (!el) return;
    el.replaceChildren();
    if (!items.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = empty;
      el.appendChild(li);
      return;
    }
    items.forEach((item) => {
      const li = document.createElement("li");
      if (item.time) {
        const t = document.createElement("span");
        t.className = "mirror-agenda-time";
        t.textContent = item.time;
        li.appendChild(t);
      }
      li.appendChild(document.createTextNode(item.text));
      el.appendChild(li);
    });
  }

  function renderWeather() {
    const box = document.getElementById("mirror-weather");
    if (!box) return;
    const w = state.weather;
    box.hidden = !w;
    if (!w) return;
    document.getElementById("mirror-temp").textContent = `${w.temp}°`;
    const cond = w.condition ? w.condition.charAt(0).toUpperCase() + w.condition.slice(1) : "";
    document.getElementById("mirror-wx-meta").textContent = cond;
    const rain = typeof w.precip_pct === "number" && w.precip_pct >= 20 ? ` · ${w.precip_pct}% rain` : "";
    document.getElementById("mirror-wx-range").textContent = `H ${w.high}° · L ${w.low}°${rain}`;
    const days = document.getElementById("mirror-wx-days");
    if (days) {
      days.innerHTML = "";
      (w.days || []).forEach((d) => {
        const li = document.createElement("li");
        const name = document.createElement("span");
        name.textContent = (d.weekday || "").slice(0, 3);
        const temps = document.createElement("span");
        temps.textContent = `${d.high}° / ${d.low}°` + (d.precip_pct >= 40 ? ` · ${d.precip_pct}%` : "");
        li.append(name, temps);
        days.appendChild(li);
      });
    }
  }

  function renderTimers() {
    const now = Date.now() / 1000;
    const mirrorTimers = document.getElementById("mirror-timers");
    const dashTimers = document.getElementById("dash-timers");

    if (mirrorTimers) {
      mirrorTimers.innerHTML = "";
      state.timers.forEach((t) => {
        const rem = typeof t.ends_at === "number" ? t.ends_at - now : t.remaining_s;
        const pill = document.createElement("div");
        pill.className = "mirror-timer-pill";
        pill.textContent = `${t.label} · ${formatSec(rem)}`;
        mirrorTimers.appendChild(pill);
      });
    }

    if (dashTimers) {
      dashTimers.innerHTML = "";
      if (!state.timers.length) {
        dashTimers.innerHTML = '<li class="muted">No active timers.</li>';
      } else {
        state.timers.forEach((t) => {
          const rem = typeof t.ends_at === "number" ? t.ends_at - now : t.remaining_s;
          const li = document.createElement("li");
          li.className = "timer-item";
          li.innerHTML = `<span></span><span class="timer-remaining"></span>`;
          li.children[0].textContent = `${t.label} (${t.target_room || roomId})`;
          li.children[1].textContent = formatSec(rem);
          const cancelBtn = document.createElement("button");
          cancelBtn.className = "mini danger";
          cancelBtn.textContent = "Cancel";
          cancelBtn.addEventListener("click", () => sendEnvelope("timer_action", { action: "cancel", label: t.label }));
          li.appendChild(cancelBtn);
          dashTimers.appendChild(li);
        });
      }
    }
  }

  // Clock ticker (updates every second)
  function updateClock() {
    const d = new Date();
    const tEl = document.getElementById("mirror-time");
    const dEl = document.getElementById("mirror-date");
    if (tEl) {
      tEl.textContent = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }
    if (dEl) {
      dEl.textContent = d.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
    }
    renderTimers();
    // What he said fades from the mirror after half a minute: it's a mirror first.
    const caption = document.getElementById("mirror-caption");
    if (caption) caption.style.opacity = Date.now() - state.saidAt < 30000 ? "1" : "0";
  }
  setInterval(updateClock, 1000);
  updateClock();

  // Wire Dashboard interactive controls
  function bindDashboardControls() {
    const saveTokenBtn = document.getElementById("save-token-btn");
    const tokenInput = document.getElementById("token-input");
    if (tokenInput && token) tokenInput.value = token;
    if (saveTokenBtn && tokenInput) {
      saveTokenBtn.addEventListener("click", () => {
        token = tokenInput.value.trim();
        localStorage.setItem("companion_token", token);
        connect();
      });
    }

    const modeLink = document.getElementById("switch-mode-link");
    if (modeLink) {
      const next = mode === "mirror" ? "dashboard" : "mirror";
      modeLink.href = `?mode=${next}&room=${encodeURIComponent(roomId)}`;
    }

    // 12-expression test bar (also triggers real body.py head gestures when connected!)
    const emoRow = document.getElementById("emo-buttons");
    if (emoRow) {
      window.COMPANION_EMOTIONS.forEach((emo) => {
        const b = document.createElement("button");
        b.className = "mini";
        b.textContent = emo;
        b.addEventListener("click", () => {
          face.setAsleep(false);
          face.setEmotion(emo);
          sendEnvelope("gesture_action", { name: emo });
          renderPose();
        });
        emoRow.appendChild(b);
      });
    }

    const danceBtn = document.getElementById("dance-btn");
    if (danceBtn) {
      danceBtn.addEventListener("click", () => {
        sendEnvelope("dance_action", {});
      });
    }

    // Add task form
    const taskForm = document.getElementById("task-form");
    const taskInput = document.getElementById("task-input");
    if (taskForm && taskInput) {
      taskForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const title = taskInput.value.trim();
        if (!title) return;
        sendEnvelope("task_add", { title, list_name: "tasks" });
        taskInput.value = "";
      });
    }

    // Quick timer buttons
    document.querySelectorAll("[data-timer-sec]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sec = Number(btn.getAttribute("data-timer-sec")) || 300;
        sendEnvelope("timer_action", { action: "start", duration_seconds: sec });
      });
    });

    // Smart-home quick toggles
    document.querySelectorAll("[data-ha-light]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-ha-light");
        const on = btn.getAttribute("data-ha-on") === "true";
        sendEnvelope("ha_action", { domain: "light", target, on });
      });
    });

    // Typed command + tap-to-talk fallback
    const cmdForm = document.getElementById("cmd-form");
    const cmdInput = document.getElementById("cmd-input");
    if (cmdForm && cmdInput) {
      cmdForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const text = cmdInput.value.trim();
        if (!text) return;
        pushTranscript("You", text);
        renderState();
        sendEnvelope("text_command", { text });
        cmdInput.value = "";
      });
    }

    const bargeBtn = document.getElementById("barge-in-btn");
    if (bargeBtn) {
      bargeBtn.addEventListener("click", () => {
        sendEnvelope("barge_in", { reason: "dashboard_button" });
      });
    }

    const pttBtn = document.getElementById("ptt-btn");
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (pttBtn) {
      if (!SpeechRec) {
        pttBtn.textContent = "Mic (Use Text Input)";
        pttBtn.disabled = true;
      } else {
        const rec = new SpeechRec();
        rec.lang = "en-US";
        rec.interimResults = false;
        rec.addEventListener("result", (ev) => {
          const spoken = ev.results[0][0].transcript;
          pushTranscript("You", spoken);
          renderState();
          sendEnvelope("vad_end", {});
          sendEnvelope("text_command", { text: spoken });
        });
        rec.addEventListener("end", () => {
          pttBtn.textContent = "Tap to Talk";
        });
        pttBtn.addEventListener("click", () => {
          pttBtn.textContent = "Listening...";
          sendEnvelope("wake_detected", { rms: 0.5, snr: 15.0 });
          rec.start();
        });
      }
    }
  }

  window.companion = { face, voice, mic, music, state };   // for the browser console

  bindDashboardControls();
  renderState();
  connect();
})();
