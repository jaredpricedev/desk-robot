# Whole-Home Companion Refactor — Master Spec

## 1. Objective
Refactor `cgro00/desk-robot` from a 1-to-1 robot/server setup into a **Single Brain, Many Bodies** home companion:
- One central Python hub (`server/`) managing persona, memory, Home Assistant, vision, and voice.
- Multiple thin clients (`desk_robot` ESP32, `magic_mirror` web UI, `dashboard` web UI) connected over local WebSockets.
- Sub-second perceived latency via local reflexes, streaming audio (or realtime speech-to-speech), true barge-in, and a fast-path intent router for Alexa-style commands.

## 2. Constraints & Non-Goals
- **Preserve V2 Hardware:** Do not break existing pinouts, OLED drivers, or USB serial assembly/calibration commands in `firmware/`.
- **Local-First:** All device-to-hub traffic stays on the local LAN. No cloud relay required for smart-home control.
- **Incremental Rollout:** Keep the repo runnable at the end of every phase.
- **No Hardcoded Secrets:** All API keys, Home Assistant tokens, and WiFi credentials must stay in env vars or gitignored config files.

## 3. Target Architecture
    desk-robot/
    ├── firmware/          # ESP32S3: room_id, servo easing, idle fallback, barge-in audio abort
    ├── server/
    │   ├── hub/           # Multi-client WS registry, wake-word arbitration, presence & room handoff
    │   ├── voice/         # Streaming VAD/STT/TTS (or realtime S2S), local reflexes, barge-in
    │   ├── brain/         # Fast-path intent router, LLM client, stage-direction parser, modes
    │   ├── vision/        # Camera show-and-tell, face recognition, wave/phone/presence triggers
    │   ├── memory/        # SQLite episodic memory, mood state vector, speaker/user profiles
    │   └── tools/         # Home Assistant bridge, timers, task/momentum tracker
    ├── web/               # Shared frontend (?mode=mirror and ?mode=dashboard)
    └── deploy/            # Docker Compose / systemd unit for always-on home server

## 4. Core WebSocket Contract (Hub <-> Bodies)
All messages are JSON envelopes: `{"type": "...", "room_id": "...", "ts": 1700000000.0, "payload": {...}}`.

### Client -> Hub
- `register`: `{"device_type": "desk_robot|magic_mirror|dashboard", "capabilities": ["oled", "servos", "camera", "speaker", "mic", "touch"]}`
- `wake_detected`: `{"rms": 0.42, "snr": 12.5}` (used for multi-room arbitration)
- `audio_chunk` / `vad_end`: binary or base64 PCM audio stream + end-of-speech signal
- `barge_in`: triggered when mic detects speech during active playback
- `vision_event`: `{"event": "wave|phone_detected|person_entered|show_and_tell", "frame_b64": "..."}`

### Hub -> Client
- `wake_grant` / `wake_cancel`: arbitration result within 300ms
- `reflex`: `{"emo": "thinking", "tilt": 10, "sfx": "chirp_01"}` (fired immediately on `vad_end`)
- `choreography`: `{"emo": "skeptical", "pan": -15, "tilt": 5, "duration_ms": 400}`
- `abort_audio`: immediately flushes speaker buffer on barge-in
- `state_sync`: pushes active timers, tasks, and `active_room` status to web clients

## 5. Phased Execution Plan

### Phase 1: Multi-Client Hub, Reflexes & Servo Easing
- **Hub (`server/hub/`):** Refactor WebSocket handler into a multi-client device registry keyed by `room_id`. Add a 300ms wake-word arbitration window (highest RMS/SNR wins; others receive `wake_cancel`). Track `active_room` state for room-to-room handoff.
- **Voice (`server/voice/`):** Add immediate `reflex` dispatch on `vad_end` before LLM completion. Upgrade to streaming LLM -> streaming TTS (with pluggable realtime speech-to-speech backend). Implement `abort_audio` handling for true barge-in.
- **Firmware (`firmware/`):** Add `ROOM_ID` to `config.h`, ease-in/ease-out servo interpolation curves, `abort_audio` speaker buffer flush, and an idle "inner life" loop (subtle glances, blinks, dozing off when inactive).
- **Acceptance Criteria:**
  - Two mock WS clients + one ESP32 connect simultaneously without collision.
  - Sending `wake_detected` from two clients within 200ms grants only the higher-SNR client.
  - `vad_end` triggers a `reflex` frame in less than 100ms; barge-in stops playback immediately.

### Phase 2: Fast-Path Router & Home Assistant (Alexa Replacement)
- **Fast Path (`server/brain/fast_path.py`):** Intercept deterministic commands (lights, climate, timers, quick list capture) before the LLM and return cached/templated in-character confirmations.
- **Tools (`server/tools/`):** Add Home Assistant REST/WS (or MCP) bridge and a shared task/momentum tracker (local SQLite or HA to-do lists) that logs completed items.
- **LLM Fallback:** Expose the same tools to the LLM for complex, multi-step, or open-ended requests.
- **Acceptance Criteria:**
  - "Turn off kitchen lights" and "Set a 5 minute timer" execute via Fast Path in less than 300ms without an LLM call.
  - Unit tests cover intent parsing, timer handoff, and mocked Home Assistant API calls.

### Phase 3: Shared Web Client (Magic Mirror & Home Dashboard)
- **Frontend (`web/`):** Lightweight web app served by the hub supporting:
  - `?mode=mirror`: pure `#000000` background, high-contrast white/amber vector face, clock, weather, top 3 priorities, morning/evening briefing card.
  - `?mode=dashboard`: touch-friendly task checklists, active timers, smart-home quick toggles, live transcript, tap-to-talk fallback.
- **Face Renderer:** Shared SVG/Canvas component implementing all 12 expressions (`neutral`, `happy`, `sad`, `angry`, `surprised`, `sleepy`, `thinking`, `curious`, `skeptical`, `excited`, `love`, `confused`) + blinking.
- **Presence & Deployment (`deploy/`):** Integrate Home Assistant mmWave/motion presence to wake mirrors and sleep idle rooms. Add Docker Compose / systemd unit for always-on hosting.
- **Acceptance Criteria:**
  - Opening `?mode=mirror` and `?mode=dashboard` connects to the hub WS, renders live `choreography`/`state_sync` frames, and stays synced across rooms when timers or tasks change.

### Phase 4: Choreography, Memory, Vision & Guest Modes
- **Stage Directions (`server/brain/`):** Parse and strip inline LLM tags (`[emo:happy]`, `[nod]`, `[tilt:-15]`, `[sfx:chirp]`) before TTS and emit timed `choreography` frames synced with audio playback.
- **Memory & Mood (`server/memory/`):** Local SQLite store (with optional `sqlite-vec`) for summarized episodic memories, inside jokes, open commitments, and completed-task counts. Maintain a dynamic mood vector (`energy`, `curiosity`, `sass`, `focus_strictness`) and time-of-day contextual modes (morning launch, office focus, evening wind-down).
- **Vision & Recognition (`server/vision/`):**
  - Lightweight local face embeddings (or speaker diarization) to identify household members vs. new guests.
  - Multimodal "Show & Tell" pipeline to capture a high-res frame on demand and react in character.
  - Controlled proactive triggers (wave greeting, phone-in-focus-mode callout, quiet-room re-entry one-liner) with cooldown timers so it never nags.
  - Triggerable Guest/Party modes (e.g., 20 Questions, camera-based light roast, desk DJ).
- **Acceptance Criteria:**
  - Inline tags are never spoken aloud by TTS and emit valid `choreography` frames.
  - Completed tasks, user profiles, and episodic summaries persist across restarts and inject into morning/evening momentum prompts.
  - Proactive triggers enforce cooldown windows and can be muted per room.
