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
      const caps = mode === "mirror" ? ["display", "speaker"] : ["display", "touch", "mic"];
      sendEnvelope("register", {
        token,
        device_type: deviceType,
        capabilities: caps,
      });
    });

    ws.addEventListener("message", (ev) => {
      if (typeof ev.data !== "string") return;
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
      const lvl = typeof payload.level === "number" ? payload.level : -1;
      face.setTalking(lvl >= 0, Math.min(1, Math.max(0, lvl * 3.5)));
    } else if (type === "reflex") {
      face.applyChoreography({ emo: payload.emo || "thinking", tilt: payload.tilt || 10, asleep: false });
      if (typeof payload.tilt === "number") state.tilt = payload.tilt;
      document.body.classList.remove("room-asleep");
      renderPose();
    } else if (type === "abort_audio") {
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

    // Mirror caption + briefing + priorities
    const caption = document.getElementById("mirror-caption");
    if (caption) caption.textContent = state.lastSaid || "";

    const prio = document.getElementById("mirror-priorities");
    if (prio) {
      prio.innerHTML = "";
      const top3 = state.tasks.slice(0, 3);
      if (!top3.length) {
        prio.innerHTML = '<li class="muted">No open priorities</li>';
      } else {
        top3.forEach((t, idx) => {
          const li = document.createElement("li");
          li.textContent = `${idx + 1}. ${t.title}`;
          prio.appendChild(li);
        });
      }
    }

    const briefTitle = document.getElementById("mirror-briefing-title");
    const briefBody = document.getElementById("mirror-briefing-body");
    if (briefTitle && briefBody) {
      const hr = new Date().getHours();
      if (hr < 12) {
        briefTitle.textContent = "Morning Launch";
        briefBody.textContent = `${state.tasks.length} open priorities · Room: ${state.activeRoom}`;
      } else if (hr < 18) {
        briefTitle.textContent = "Afternoon Momentum";
        briefBody.textContent = `${state.completedRecent} completed today · ${state.tasks.length} remaining`;
      } else {
        briefTitle.textContent = "Evening Wind-Down";
        briefBody.textContent = `${state.completedRecent} finished today · Ready for tomorrow`;
      }
    }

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

  bindDashboardControls();
  renderState();
  connect();
})();
