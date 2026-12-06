"""desk-robot brain server.

Run with:  python -m brain.main   (from the server/ directory, venv active)

Three jobs:
  1. WebSocket server the robot connects to over WiFi.
  2. An interactive console so you can talk to the brain and puppet the
     robot from your keyboard right now.
  3. Listening: hears "hey Rocky" on the mic, sends what you say to
     the language model, and speaks the reply through the robot (or the Mac).

A reply is a pipeline, not a wait: the model's words stream in, each
finished sentence goes to the voice as soon as it exists, and the voice's
audio streams to the speaker as it's made. If you start talking again
before Rocky has begun speaking, the reply is dropped and he listens to
the rest of what you're saying, then answers once.

Console commands:
  ask <question>   send a question to the brain, print and speak the reply
  say <text>       speak text (robot speaker if connected, else the Mac)
  volume <0-1>     set the robot's speaker volume
  track on|off     face tracking (head follows you)
  listen           toggle listening on the microphone
  mic              3-second level meter to check the microphone
  emo <name>       push a face to the connected robot
  pan <deg>        push a head turn to the connected robot
  tilt <deg>       push a head nod to the connected robot
  gesture <name>   try an emotion's body language (face + head moves)
  status           show whether a robot is connected
  quit
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import json
import math
import os
import queue
import random
import re
import secrets
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import websockets

from hub import HubRegistry, PresenceManager, WakeArbitrator, extract_token, make_envelope, parse_message
from memory import MemoryStore, Mood, events_in_words
from memory.journal import Journal
from tools.calendar_ics import LocalEvents
from tools.news import NewsClient
from tools import (
    CalendarClient,
    HomeAssistantClient,
    ReminderManager,
    TOOL_SCHEMAS,
    TaskTracker,
    TimerManager,
    WeatherClient,
    WebLookupClient,
    build_tool_actions,
)
from vision import GuestModeManager, IdentityRecognizer, ProactiveTriggerEngine, ShowAndTellPipeline
from voice import BargeInController, ReflexConfig, ReflexDispatcher, VoiceBackend, create_voice_backend

from . import computer, config, decisions, drawing, eye_tricks, faces, house_voice, initiative, mouth, personality, pictionary, settings
from . import focus as focus_mode
from . import watch as watch_mode
from .body import Body
from .dance import Dancer, length as dance_length
from .fast_path import FastPathRouter
from .stage_directions import emit_timed_choreography, parse_stage_directions
from .thinking import Interrupted, RobotBrain
from .ears import Ears, normalize, strip_wake_word
from .screen_ears import ScreenEars
from .people import FaceModel, People, Speakers, VoiceModel, introduction
from . import routines, sound
from .eyes import Eyes, resolve_web_asset, rotate_jpeg
from .perception import Perception
from .tracker import Tracker

robot_socket: websockets.ServerConnection | None = None
robot_peer: str | None = None      # the active robot's address, and when it last sent anything (it sends a
robot_heard_at = 0.0               # heartbeat every 5 s, and mic audio and camera frames far more often)
robot_fw = ""                      # its firmware version, from its hello
hub_registry = HubRegistry(default_room=config.DEFAULT_ROOM_ID)
wake_arbitrator = WakeArbitrator(hub_registry, window_ms=config.WAKE_ARBITRATION_MS)
reflex_dispatcher = ReflexDispatcher(
    hub_registry,
    ReflexConfig(emo=config.REFLEX_EMO, tilt=config.REFLEX_TILT, sfx=config.REFLEX_SFX),
)
barge_in_controller = BargeInController(hub_registry)
ha_client = HomeAssistantClient(url=config.HA_URL, token=config.HA_TOKEN)
task_tracker = TaskTracker(config.COMPANION_DB_PATH)
timer_manager = TimerManager(active_room_provider=lambda: hub_registry.active_room)
reminder_manager = ReminderManager(config.COMPANION_DB_PATH, active_room_provider=lambda: hub_registry.active_room)
calendar_client = CalendarClient(local=LocalEvents(config.COMPANION_DB_PATH))
web_lookup_client = WebLookupClient()
weather_client = WeatherClient()
presence_manager = PresenceManager(hub_registry, idle_sleep_s=config.PRESENCE_IDLE_SLEEP_S)
memory_store = MemoryStore(config.COMPANION_DB_PATH)
journal = Journal(memory_store)   # writes each conversation up once it winds down (memory/journal.py)
_hello_due: dict | None = None     # first talk today (or a milestone) not yet greeted: memory_store.note_talk()
_last_human_at = 0.0
_sent_to_sleep = False            # "Rocky, sleep": no unprompted lines until someone talks to him again
speaking_up = initiative.Initiative(min_gap_s=config.PROACTIVE_MIN_GAP_S, quiet_hours=config.PROACTIVE_QUIET_HOURS)
mood = Mood(*memory_store.load_mood_state())   # his mood: things nudge it, it settles back (memory/mood.py)
recognizer = IdentityRecognizer(memory_store)
proactive_engine = ProactiveTriggerEngine()
guest_modes = GuestModeManager()
show_and_tell: ShowAndTellPipeline | None = None
active_user_name: str = config.HUMAN_NAME
speaker_role: str = "unknown"   # who's talking, as far as he can tell: "household", "guest" or "unknown"
people_book = People(memory_store)   # voice and face prints of the people he knows (brain/people.py)
speakers = Speakers(people_book, config.HUMAN_NAME, [*config.HOUSEHOLD, config.HUMAN_NAME])
voice_model: VoiceModel | None = None
face_model: FaceModel | None = None
faces_seen: dict[str, float] = {}   # who his camera saw lately: name → when
_turn_voice = None                  # the voice print of what's being answered, if there is one
voice_backend: VoiceBackend | None = None


def _announce_room_sync(target_room: str, message: str) -> str:
    """Thread-safe intercom helper callable from Fast Path or LLM tool thread."""
    if main_loop is not None and main_loop.is_running():
        asyncio.run_coroutine_threadsafe(_announce_room(target_room, message), main_loop)
    where = "all rooms" if target_room == "all" else target_room
    return f"Broadcast to {where}: {message}"


fast_path_router = FastPathRouter(
    ha_client,
    timer_manager,
    task_tracker,
    weather=weather_client,
    reminders=reminder_manager,
    calendar=calendar_client,
    memory=memory_store,
    announce_fn=_announce_room_sync,
    news=NewsClient(config.NEWS_FEEDS),
    speaker_role=lambda: speaker_role,
    unlock_by_voice=config.UNLOCK_BY_VOICE,
    lock_pin=os.environ.get("LOCK_PIN", ""),
    ha_calendar=config.HA_CALENDAR,
    routines=routines.load,
    human=lambda: active_user_name,
)
fast_path_router.sound = lambda cmd, room: _sound_request_sync(cmd, room)   # (defined further down)
_greeting = 0                      # connections still saying hello (each may hold a message for up to 2 s)
MAX_GREETING = 8
MIN_TOKEN_LEN = 16
_bad_token = asyncio.Lock()        # wrong tokens wait out their second one at a time, however many come at once
brain: RobotBrain | None = None  # created in main() once the event loop exists
ears: Ears | None = None
# (text, when speech began, when it ended, when the transcript was ready)
heard: asyncio.Queue[tuple] = asyncio.Queue()   # (text, started_at, ended_at, heard_at[, (room, device)])
# A mirror's (or dashboard's) own ears, by connection; "loading" while its models load.
screen_ears: dict = {}
speech_started = asyncio.Event()  # the human began a new turn (set by the ears)
awake_until = 0.0  # while time.time() < this, he's awake: no wake word needed
robot_speak_done = asyncio.Event()  # robot finished playing the last reply
web_speak_done = asyncio.Event()    # a screen (the mirror) finished playing the last reply
eyes = Eyes()
head_moves: asyncio.Queue[tuple[float | None, float | None, bool]] = asyncio.Queue()
tracker: Tracker | None = None
perception: Perception | None = None
body: Body | None = None   # small head moves while he talks (body.py)
focus = focus_mode.Focus()   # focus sessions: he keeps you off your phone (focus.py)
watcher = watch_mode.Watcher()   # "tell me when the water boils" (watch.py)
watch_pose: tuple[float, float] | None = None   # where his head pointed when he started watching
# The newest sharp still from the robot (rotated like the stream) and when it arrived; asked for as soon as you
# start talking, so it's ready by the time the question is.
snapshot: tuple[bytes, float] = (b"", 0.0)
snapshot_asked_at = 0.0
snapshot_arrived = asyncio.Event()

FRAME_BYTES = 3200  # 100 ms of 16 kHz s16le per audio frame to the robot
# How far ahead of the robot's playback its audio may run. The voice is made faster than it plays; sent all at once,
# seconds of it queue on the WiFi link in front of everything else for the robot, its heartbeat replies among them,
# and it drops the connection mid-reply (the face freezes, the camera goes away). Two seconds rides out WiFi hiccups.
ROBOT_AUDIO_AHEAD_S = 2.0

# What the live-view console shows and can change (see console_state / console_command).
current_emotion = "neutral"
current_variant = 0   # which of the emotion's looks is showing (faces.py variants)
_last_look: dict[str, int] = {}             # the look each emotion had last time
_look_counts: tuple[str, dict[str, int]] | None = None   # (pack id, emotion: how many looks) for the pack in use


def look_counts() -> dict[str, int]:
    """How many looks each emotion has in the face pack in use."""
    global _look_counts
    pack_id = current_settings["face"]["pack"]
    if _look_counts is None or _look_counts[0] != pack_id:
        _, pack = faces.load_or_default(pack_id)
        _look_counts = (pack_id, {e: faces.look_count(pack, e) for e in config.EMOTIONS})
    return _look_counts[1]


def choose_look(name: str) -> int:
    """He's about to show emotion `name`: which of its looks. The same emotion again keeps the look it has; a new one
    gets any of its looks but the one it had last time. The robot and the web faces are all told the same."""
    global current_emotion, current_variant
    n = look_counts().get(name, 1)
    if name == current_emotion and current_variant < n:
        v = current_variant
    elif n > 1:
        v = random.randrange(n - 1)
        if v >= _last_look.get(name, 0):
            v += 1
    else:
        v = 0
    _last_look[name] = v
    current_emotion, current_variant = name, v
    return v
speaker_volume = 0.7        # mirrors firmware SPEAKER_VOLUME until changed here
speaker_out = config.SPEAKER_OUT   # "robot" or "computer"; the live view can switch it
thinking = False            # a reply is being composed (before it's spoken)
roam_moving_until = 0.0     # the robot's own head moves (the "roam" idle screen): until then the camera is turning
TUNABLE = {                 # config knobs the console may change live: (min, max)
    "VAD_THRESHOLD": (0.1, 0.95),
    "TURN_THRESHOLD": (0.1, 0.95),
    "TURN_MAX_SILENCE": (0.5, 6.0),
    "AWAKE_SECONDS": (10.0, 600.0),
}
VOICE_TUNABLE = {           # speaker tuning the console may change live (mouth.Leveler reads these per reply)
    "TTS_LEVEL": (0.08, 0.40),
    "TTS_HIGHPASS_HZ": (0.0, 600.0),
    "TTS_PRESENCE_DB": (0.0, 12.0),
}


async def send_to_robot(payload: dict) -> bool:
    global current_emotion, current_variant
    kind = payload.get("type")
    room = hub_registry.active_room or config.DEFAULT_ROOM_ID
    web_sent = 0
    if kind == "emotion":
        name = payload.get("name", current_emotion)
        v = payload["v"] if isinstance(payload.get("v"), int) else choose_look(name)
        current_emotion, current_variant = name, v
        payload = {**payload, "v": v}
        if body is not None:
            body.feel(current_emotion)
        web_sent = await hub_registry.broadcast(
            make_envelope("choreography", room, {"emo": current_emotion, "v": v}),
            device_types={"magic_mirror", "dashboard"},
        )
    # Where the head was last sent, whoever sent it (the dashboard's sliders, `look`, tracking, a dance, body
    # language), for the dashboard: its sliders show this. Asleep, the robot centers the head itself.
    if kind in ("pan", "tilt") and isinstance(payload.get("deg"), (int, float)):
        eyes.tracking_info[kind] = payload["deg"]
        web_sent = await hub_registry.broadcast(
            make_envelope("choreography", room, {kind: float(payload["deg"])}),
            device_types={"magic_mirror", "dashboard"},
        )
    elif kind == "trick":
        # An eye trick (brain/eye_tricks.py): the mirror and dashboard faces do it too.
        web = {"trick": payload.get("name")}
        web.update({k: payload[k] for k in ("arg", "ms") if k in payload})
        web_sent = await hub_registry.broadcast(make_envelope("choreography", room, web),
                                                device_types={"magic_mirror", "dashboard"})
    elif kind == "asleep":
        asleep_on = bool(payload.get("on"))
        if asleep_on:
            eyes.tracking_info.update(pan=0.0, tilt=0.0)
        web_sent = await hub_registry.broadcast(
            make_envelope("choreography", room, {"asleep": asleep_on, **({"pan": 0.0, "tilt": 0.0} if asleep_on else {})}),
            device_types={"magic_mirror", "dashboard"},
        )
    if robot_socket is None:
        if not web_sent:
            print("(no robot connected — command not sent)")
        return web_sent > 0
    await robot_socket.send(json.dumps(payload))
    return True


def pick_mic_source() -> None:
    """auto: the robot's mic while it's connected, the Mac's otherwise. A computer input that isn't plugged in
    counts as auto until it is (Ears has the system default open meanwhile)."""
    if ears is None:
        return
    mode = config.MIC_SOURCE
    if mode == "mac" and ears.device_missing:
        mode = "auto"
    if mode == "auto":
        source = "robot" if robot_socket is not None else "mac"
    else:
        source = mode
    if source != ears.source:
        ears.set_source(source)
        if source == "mac" and not ears.has_mac_mic:
            print(f"(no Mac mic: {ears.mac_error} — nothing is listening until the robot connects)")
        else:
            print("listening through the robot mic" if source == "robot" else f"listening through \"{ears.device_name}\"")


# Why the robot's WiFi last dropped (the reason code its WiFi stack reported: 802.11's, or ESP-IDF's 200+).
WIFI_DROP_REASONS = {
    2: "the router's login timed out", 3: "the router dropped it", 4: "the router dropped it for going quiet",
    8: "it left the network", 15: "WiFi password handshake timed out", 200: "lost the router's signal",
    201: "router not found", 202: "WiFi login failed", 203: "router refused it", 204: "WiFi handshake timed out",
    205: "connection failed",
}


def robot_health(hello: dict) -> str:
    """Firmware 0.4.3+ says in its hello how it's been: why it last restarted, its signal, and how often WiFi and
    the link have dropped since. Shown on the "robot connected!" line, so a drop explains itself."""
    num = lambda k: hello.get(k) if isinstance(hello.get(k), (int, float)) and not isinstance(hello.get(k), bool) else None
    if num("up_s") is None:
        return ""
    up = int(num("up_s"))
    parts = [f"up {up // 3600}h{up % 3600 // 60:02d}m" if up >= 3600 else f"up {up // 60}m{up % 60:02d}s"]
    if isinstance(hello.get("boot"), str):
        parts.append(f"last restart: {hello['boot'][:80]}")
    if num("rssi") is not None:
        parts.append(f"WiFi {int(num('rssi'))} dBm" + (", low transmit power" if hello.get("tx_low") is True else ""))
    drops, links = num("wifi_drops") or 0, num("link_drops") or 0
    if drops:
        code = int(num("drop_reason") or 0)
        why = WIFI_DROP_REASONS.get(code, "reason")
        down = f", down {num('down_s'):.0f} s" if num("down_s") else ""
        ago = f", {int(num('drop_ago_s'))} s ago" if num("drop_ago_s") is not None else ""
        parts.append(f"WiFi dropped {int(drops)}x since then (last: {why} {code}{down}{ago})")
    if links:
        parts.append(f"link dropped {int(links)}x")
    if (num("stall_ms") or 0) > 1000:   # 0.4.3+: its main loop froze (the brain heard nothing meanwhile)
        part = str(hello.get("stall_part", "?"))[:20]
        parts.append(f"its loop FROZE for {num('stall_ms') / 1000:.1f} s, in {part}")
    if (num("face_gap_ms") or 0) > 1000:
        parts.append(f"face froze for {num('face_gap_ms') / 1000:.1f} s")
    return "; " + "; ".join(parts)


def _sync_active_robot() -> None:
    """Keep legacy V2 globals (`robot_socket`, `robot_peer`, `robot_fw`) synced to the active desk_robot."""
    global robot_socket, robot_peer, robot_fw, robot_heard_at
    active = hub_registry.active_robot()
    if active is None:
        robot_socket = None
        robot_peer = None
        robot_fw = ""
    else:
        robot_socket = active.websocket
        robot_peer = active.peer
        robot_fw = active.fw
        robot_heard_at = active.last_seen


async def _init_desk_robot(client) -> None:
    """Send V2 startup state to a newly connected ESP32 desk_robot."""
    on_mic = ears.source == "robot" if ears is not None else config.MIC_SOURCE in ("auto", "robot")
    await client.send_json({"type": "mic", "on": on_mic})
    await client.send_json({"type": "stream", "on": True, "fps": config.CAMERA_FPS, "size": config.CAMERA_STREAM_SIZE})
    # No idle head glances: they fight deliberate looks. The eyes still move.
    await client.send_json({"type": "glance", "on": False})
    await client.send_json(settings.robot_payload(current_settings))
    _, pack = faces.load_or_default(current_settings["face"]["pack"])
    await client.send_json(faces.robot_message(pack))
    await client.send_json({"type": "volume", "level": speaker_volume})
    await client.send_json({"type": "asleep", "on": time.time() >= awake_until})


WEB_DIR = (Path(__file__).resolve().parents[2] / "web").resolve()
WEB_PAGES = ("/", "/mirror", "/dashboard", "/web", "/web/")


def serve_web_client(connection: websockets.ServerConnection, request) -> object | None:
    """A plain page load on the robot's port gets the web client (web/: the mirror and the dashboard), so a screen
    anywhere on the WiFi needs only this address: http://<this computer>:8765/mirror?room=hallway. The files are
    static and hold no secrets; the page still needs ROBOT_TOKEN to connect. WebSocket upgrades pass through."""
    if "websocket" in request.headers.get("Upgrade", "").lower():
        return None
    path = urllib.parse.urlsplit(request.path).path
    if path in WEB_PAGES:
        name = "index.html"
    elif path.startswith("/web/"):
        name = path[len("/web/"):]
    else:
        return connection.respond(404, "Not found\n")
    found = resolve_web_asset(WEB_DIR, name)
    if found is None:
        return connection.respond(404, "Not found\n")
    target, ctype = found
    body = target.read_bytes()
    from websockets.datastructures import Headers
    from websockets.http11 import Response
    return Response(200, "OK", Headers([
        ("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-cache"),
        ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY")]), body)


async def handle_robot(websocket: websockets.ServerConnection) -> None:
    global robot_socket, roam_moving_until, robot_peer, robot_heard_at, robot_fw, _greeting, awake_until
    peer = websocket.remote_address[0] if websocket.remote_address else "?"
    # Anyone on the WiFi can reach this port, so the first message must be a
    # `hello` (V2 firmware) or `register` (Phase 1 envelope) carrying the shared
    # ROBOT_TOKEN from server/.env. Anything else is dropped without a reply.
    if _greeting >= MAX_GREETING:      # a flood of connections that never say hello
        await websocket.close(1013)
        return
    _greeting += 1
    try:
        first = await asyncio.wait_for(websocket.recv(), timeout=2)
        parsed = parse_message(first) if isinstance(first, str) and len(first) <= 4096 else None
    except (asyncio.TimeoutError, websockets.ConnectionClosed):
        parsed = None
    finally:
        _greeting -= 1
        first = None

    expected = os.environ.get("ROBOT_TOKEN", "")
    if len(expected) < MIN_TOKEN_LEN or expected == "change-me":   # the example's placeholder: everyone knows it
        print(f"(refusing client: set ROBOT_TOKEN in server/.env and firmware/include/secrets.h to the same random "
              f"string of at least {MIN_TOKEN_LEN} characters, e.g. from "
              f"`python3 -c \"import secrets; print(secrets.token_hex(16))\"`)")
        await websocket.close(1008)
        return

    if parsed is None:
        print(f"(refused a connection from {peer}: bad or missing handshake)")
        async with _bad_token:
            await asyncio.sleep(1)
        await websocket.close(1008)
        return

    msg_type, room_id, payload, raw = parsed
    offered = extract_token(raw, payload).encode()  # bytes: compare_digest rejects non-ASCII str
    if msg_type not in ("hello", "register") or not secrets.compare_digest(offered, expected.encode()):
        print(f"(refused a connection from {peer}: bad or missing token)")
        async with _bad_token:   # a wrong token costs a second, one at a time: no rapid guessing in parallel
            await asyncio.sleep(1)
        await websocket.close(1008)
        return

    is_legacy = msg_type == "hello"
    device_type = "desk_robot" if is_legacy else str(payload.get("device_type") or "desk_robot")
    capabilities = None if is_legacy else payload.get("capabilities")
    fw = str(payload.get("fw", raw.get("fw", "")))
    client, replaced = hub_registry.register(
        websocket=websocket,
        room_id=room_id or config.DEFAULT_ROOM_ID,
        device_type=device_type,
        capabilities=capabilities if isinstance(capabilities, list) else None,
        peer=peer,
        fw=fw,
        legacy=is_legacy,
        client_id=payload.get("client_id") if isinstance(payload.get("client_id"), str) else None,
    )
    for old in replaced:
        print(f"(client {old.client_id} reconnected from {peer}: dropping its old connection)")
        asyncio.create_task(old.websocket.close(1012))

    _sync_active_robot()
    if client.device_type == "desk_robot":
        health = robot_health(raw) if is_legacy else ""
        print(f"robot connected! (room={client.room_id}, fw {fw or '?'}, {peer}{health})")
        pick_mic_source()
        await _init_desk_robot(client)
    else:
        print(f"client connected! ({client.device_type} in room={client.room_id}, {peer}, caps={list(client.capabilities)})")
    await _broadcast_hub_state()

    try:
        async for message in websocket:
            hub_registry.touch(websocket)
            if robot_socket is websocket:
                robot_heard_at = time.time()
            if isinstance(message, bytes):
                kind = message[:1]
                active_room = hub_registry.active_room
                if kind == b"\x01" and ears is not None and len(message) % 2 == 1:
                    sender = hub_registry.get_by_ws(websocket) or client
                    if sender.device_type != "desk_robot":
                        _screen_hears(websocket, sender, message[1:])   # a mirror's or dashboard's mic
                    elif robot_socket is websocket or active_room is None or sender.room_id == active_room:
                        # The live robot always: a question asked at the mirror mustn't leave it deaf.
                        ears.push_audio(message[1:])  # 1 type byte + whole 16-bit samples
                elif kind == b"\x02":
                    if robot_socket is websocket or client.room_id == active_room:
                        eyes.push_frame(message[1:])
                elif kind == b"\x03":
                    on_snapshot(message[1:])
                continue

            ev = parse_message(message)
            if ev is None:
                continue
            ev_type, ev_room, ev_payload, event = ev
            msg_room = ev_room or client.room_id

            if ev_type == "register":
                new_type = str(ev_payload.get("device_type") or client.device_type)
                new_caps = ev_payload.get("capabilities")
                hub_registry.register(
                    websocket=websocket,
                    room_id=msg_room,
                    device_type=new_type,
                    capabilities=new_caps if isinstance(new_caps, list) else list(client.capabilities),
                    peer=peer,
                    fw=str(ev_payload.get("fw", client.fw)),
                    legacy=False,
                )
                _sync_active_robot()
                await hub_registry.broadcast_state_sync()
                continue

            if ev_type == "wake_detected":
                rms = float(ev_payload.get("rms", 0.0) or 0.0)
                snr = float(ev_payload.get("snr", 0.0) or 0.0)
                wake_arbitrator.submit(client, rms=rms, snr=snr)
                continue

            if ev_type == "audio_chunk":
                b64 = ev_payload.get("pcm_b64") or ev_payload.get("data")
                if isinstance(b64, str) and ears is not None:
                    if hub_registry.active_room is None or msg_room == hub_registry.active_room:
                        try:
                            pcm = base64.b64decode(b64)
                            if len(pcm) % 2 == 0:
                                ears.push_audio(pcm)
                        except Exception:
                            pass
                continue

            if ev_type == "vad_end":
                await reflex_dispatcher.dispatch_vad_end(msg_room, v=choose_look("thinking"))
                if client.device_type == "desk_robot":
                    asyncio.ensure_future(request_snapshot(force=True))
                continue

            if ev_type == "barge_in":
                await barge_in_controller.handle_barge_in(
                    msg_room,
                    reason=str(ev_payload.get("reason") or "barge_in"),
                )
                continue

            if ev_type == "presence_event":
                await presence_manager.update_presence(
                    msg_room,
                    bool(ev_payload.get("occupied", True)),
                    sensor_entity=str(ev_payload.get("sensor_entity") or ""),
                )
                await _broadcast_hub_state()
                continue

            if ev_type == "task_add":
                title = str(ev_payload.get("title") or "").strip()
                if title:
                    task_tracker.add_task(
                        title,
                        list_name=str(ev_payload.get("list_name") or "tasks"),
                        room_id=msg_room,
                    )
                    await _broadcast_hub_state()
                continue

            if ev_type == "task_complete":
                title = str(ev_payload.get("title") or "").strip()
                if title:
                    task_tracker.complete_task(title, room_id=msg_room)
                    await _broadcast_hub_state()
                continue

            if ev_type == "timer_action":
                act = str(ev_payload.get("action") or "start").lower()
                if act == "start":
                    dur = float(ev_payload.get("duration_seconds") or 300)
                    timer_manager.start_timer(dur, label=str(ev_payload.get("label") or ""), room_id=msg_room)
                elif act == "cancel":
                    timer_manager.cancel_timer(
                        label=str(ev_payload.get("label") or "") or None,
                        timer_id=str(ev_payload.get("timer_id") or "") or None,
                    )
                await _broadcast_hub_state()
                continue

            if ev_type == "ha_action":
                domain = str(ev_payload.get("domain") or "light").lower()
                if domain == "light":   # (on a worker thread: Home Assistant can take seconds)
                    await asyncio.to_thread(
                        ha_client.control_light,
                        str(ev_payload.get("target") or msg_room),
                        bool(ev_payload.get("on", True)),
                        brightness_pct=ev_payload.get("brightness_pct"),
                        default_area=msg_room,
                    )
                elif domain == "climate":
                    await asyncio.to_thread(
                        ha_client.set_climate,
                        str(ev_payload.get("target") or ""),
                        temperature=ev_payload.get("temperature"),
                        hvac_mode=ev_payload.get("hvac_mode"),
                        default_area=msg_room,
                    )
                await _broadcast_hub_state()
                continue

            if ev_type == "text_command":
                cmd_text = str(ev_payload.get("text") or "").strip()
                if cmd_text:
                    hub_registry.set_active_room(msg_room)
                    eyes.last_heard = cmd_text
                    await _broadcast_hub_state()
                    asyncio.create_task(_handle_text_command(
                        cmd_text, msg_room, (hub_registry.get_by_ws(websocket) or client).device_type))
                continue

            if ev_type == "mute_proactive":
                proactive_engine.mute_room(msg_room, bool(ev_payload.get("muted", True)))
                await _broadcast_hub_state()
                continue

            if ev_type == "gesture_action":
                name = str(ev_payload.get("name") or "neutral").lower()
                if name in config.EMOTIONS:
                    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
                    await wake_up()
                    await send_to_robot({"type": "emotion", "name": name})
                    if body is not None:
                        body.test(name)
                continue

            if ev_type == "dance_action":
                awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
                await wake_up()
                await send_to_robot({"type": "emotion", "name": "happy"})
                start_dance(str(ev_payload.get("name")) if isinstance(ev_payload.get("name"), str) else None)
                continue

            if ev_type == "vision_event":
                v_event = str(ev_payload.get("event") or "").lower().strip()
                frame_b64 = ev_payload.get("frame_b64")
                if v_event == "show_and_tell" and show_and_tell is not None:
                    res = await show_and_tell.prepare(
                        msg_room,
                        frame_b64=frame_b64 if isinstance(frame_b64, str) else None,
                        question=str(ev_payload.get("question") or ""),
                        user_name=active_user_name,
                    )
                    if res is not None:
                        asyncio.create_task(converse(res.prompt, interruptible=True))
                elif v_event:
                    asyncio.create_task(
                        proactive_engine.handle_trigger(
                            msg_room,
                            v_event,
                            handler=lambda r, t, prompt: converse(prompt, interruptible=True),
                        )
                    )
                continue

            if ev_type == "state":
                continue  # heartbeat every 5 s; not worth the console space
            if ev_type == "speak_done" and (hub_registry.get_by_ws(websocket) or client).device_type != "desk_robot":
                web_speak_done.set()   # the mirror played its reply
                continue
            if ev_type == "speak_done":
                robot_speak_done.set()
                dry, rssi, nxt = (event.get(k) for k in ("dry_ms", "rssi", "next_ms"))
                if isinstance(dry, int) and dry > 0:   # firmware 0.4.1+ says how it went
                    num = lambda v: v if isinstance(v, int) else "?"   # numbers only into the log
                    print(f"  (robot: the voice ran dry for {dry} ms; WiFi {num(rssi)} dBm; next reply "
                          f"buffers {num(nxt)} ms first)")
                continue
            if ev_type == "head_moving":
                # roaming: the robot moves its head itself. Hold the wave watch off while it turns, and a moment
                # after (a stop message lost with the link can't leave it off for longer than 10 s)
                roam_moving_until = time.time() + (10.0 if event.get("on") else 0.5)
                continue
            if ev_type == "temp":
                try:
                    c = float(event.get("c"))
                    if math.isfinite(c):     # NaN would make /status invalid JSON
                        eyes.temperature = c
                except (TypeError, ValueError):
                    pass  # not a number; leave the last reading
                continue
            print(f"{client.device_type}[{msg_room}]: {event}")
    except websockets.ConnectionClosed:
        pass
    finally:
        removed = hub_registry.unregister(websocket)
        gone_ears = screen_ears.pop(websocket, None)
        if isinstance(gone_ears, ScreenEars):
            gone_ears.stop()
        was_active_robot = robot_socket is websocket
        _sync_active_robot()
        if removed is not None:
            quiet = time.time() - removed.last_seen
            print(f"{removed.device_type}[{removed.room_id}] disconnected"
                  + (f" (nothing from it for {quiet:.0f} s first)" if quiet >= 3 else ""))
        if was_active_robot:
            pick_mic_source()
        await hub_registry.broadcast_state_sync()


async def handle_console_line(line: str) -> bool:
    """Returns False when the server should shut down."""
    line = line.strip()
    if not line:
        return True
    cmd, _, arg = line.partition(" ")
    cmd = cmd.lower()
    arg = arg.strip()

    if cmd == "quit":
        return False
    if cmd == "status":
        snap = hub_registry.status_snapshot()
        print(f"robot {'connected' if robot_socket else 'disconnected'} | active_room={snap['active_room']} | clients={snap['client_count']} | rooms={list(snap['rooms'].keys())}")
    elif cmd == "emo":
        if arg in config.EMOTIONS:
            await send_to_robot({"type": "emotion", "name": arg})
        else:
            print(f"emotions: {', '.join(config.EMOTIONS)}")
    elif cmd in ("pan", "tilt"):
        try:
            deg = float(arg)
            if not math.isfinite(deg):
                raise ValueError("not a number")
            deg = max(-180.0, min(180.0, deg))   # the robot clamps to its own limits; this keeps the JSON valid
            if body is not None:
                body.stop()
            await send_to_robot({"type": cmd, "deg": deg})
            if tracker is not None:
                tracker.note_pose(**{cmd: deg})
        except ValueError:
            print(f"usage: {cmd} <degrees>")
    elif cmd == "gesture":
        try:
            await _console_command("gesture", {"name": arg})
        except ValueError as e:
            print(e)
    elif cmd == "track":
        await _console_command("track", {"on": arg != "off"})   # same as the dashboard: wakes him if asleep
    elif cmd == "ask":
        if not arg:
            print("usage: ask <question>")
            return True
        await converse(arg)
    elif cmd == "listen":
        if ears is None:
            await start_listening()
        else:
            stop_listening()
    elif cmd == "mic":
        await mic_meter()
    elif cmd == "say":
        if arg:
            await say(arg)
        else:
            print("usage: say <text>")
    elif cmd == "volume":
        try:
            await set_volume(float(arg))
        except ValueError:
            print("usage: volume <0.0-1.0>")
    else:
        print("commands: ask <q> | say <text> | volume <0-1> | listen | mic | track on|off | emo <name> | gesture <name> | pan <deg> | tilt <deg> | status | quit")
    return True


# ── Rocky's abilities (called by the brain, from its worker thread) ──────────

async def look(args: dict) -> tuple:
    """Move the head, wait for it to get there, and grab a fresh frame.
    Only the axis that was asked for moves: "left"/"right" pan, "up"/
    "down"/"level" tilt, "center" both. see = false ("turn your head left", nothing asked about what's there): just
    the move, no picture, and the reply ends with his line (he described the room after every head turn)."""
    see = args.get("see", True)
    see = see.strip().lower() != "false" if isinstance(see, str) else bool(see)
    pan = tracker.pan if tracker else 0.0
    tilt = tracker.tilt if tracker else 0.0
    move_pan = move_tilt = False
    d = args.get("direction")
    try:
        amount = abs(float(args["degrees"])) if args.get("degrees") is not None else None
    except (TypeError, ValueError):
        amount = None
    # degrees: that much further from where the head is ("a little more down": 10 from -20 is -30, not -10). None: a
    # normal look that way (40 to the side, 20 up or down), or LOOK_AGAIN_DEG further if it's already there ("head
    # down" said twice goes further down, not to the same -20).
    if d in ("left", "right"):
        sign = -1 if d == "left" else 1
        pan = pan + sign * amount if amount is not None else \
            (pan + sign * LOOK_AGAIN_DEG if sign * pan >= 40.0 - 1 else sign * 40.0)
        move_pan = True
    elif d in ("up", "down"):
        sign = 1 if d == "up" else -1
        tilt = tilt + sign * amount if amount is not None else \
            (tilt + sign * LOOK_AGAIN_DEG if sign * tilt >= 20.0 - 1 else sign * 20.0)
        move_tilt = True
    elif d == "level":
        tilt, move_tilt = 0.0, True
    elif d == "center":
        pan, tilt, move_pan, move_tilt = 0.0, 0.0, True, True
    if not (move_pan or move_tilt):
        return ("Say where to look: left, right, up, down, level, or center.", None)
    pan = max(-config.TRACK_PAN_LIMIT, min(config.TRACK_PAN_LIMIT, pan))
    tilt = max(config.TRACK_TILT_MIN, min(config.TRACK_TILT_MAX, tilt))

    if tracker is not None and tracker.enabled:
        await set_tracking(False, announce=False)  # tracking would drag the head back
    await set_head_held(d != "center")
    async with (body.hold() if body is not None else _no_hold()):   # no body language until the picture is taken
        if move_pan:
            await send_to_robot({"type": "pan", "deg": pan})
        if move_tilt:
            await send_to_robot({"type": "tilt", "deg": tilt})
        if tracker is not None:
            tracker.note_pose(pan=pan if move_pan else None, tilt=tilt if move_tilt else None)
        if watcher.active:
            watch_here(pan, tilt)   # "move your head down so you can see the pot": watch there now
        if not see:
            return (_head_now(pan, tilt) + " Moved only, as asked: no picture. Say where your head went, "
                    "nothing about the room.", None, True)
        # Wait as long as the move really takes (the tracker runs a copy of the firmware's motion, body language
        # included), plus a moment for the command to arrive and the head to stop shaking, then take a sharp still
        # from the new angle.
        travel = tracker.arrival_in() if tracker is not None else 1.0
        await asyncio.sleep(travel + LOOK_SETTLE_S)
        jpeg = await best_picture(since=time.time() - 0.05, wait=1.5)
    return (_head_now(pan, tilt) + (" Fresh camera image attached." if jpeg else " No camera image available."), jpeg)


def _head_now(pan: float, tilt: float) -> str:
    pan_word = "left" if pan < -5 else "right" if pan > 5 else "center"
    if tilt <= config.TRACK_TILT_MIN + 0.5:
        tilt_word = "down, as far as it goes"
    elif tilt >= config.TRACK_TILT_MAX - 0.5:
        tilt_word = "up, as far as it goes"
    else:
        tilt_word = "down" if tilt < -5 else "up" if tilt > 5 else "level"
    return f"Head is now at pan {pan:.0f} deg ({pan_word}), tilt {tilt:.0f} deg ({tilt_word})."


LOOK_AGAIN_DEG = 15.0  # "head down" when it's already down: this much further
LOOK_SETTLE_S = 0.3  # after the head arrives: WiFi, servo lag, and the head settling before the picture


@contextlib.asynccontextmanager
async def _no_hold():
    yield
head_held = False  # he was told to look somewhere and is holding that pose


async def set_head_held(held: bool) -> None:
    """Remember that a deliberate look is in effect (shown on the console).
    Idle glances are always off, so nothing else needs to move."""
    global head_held
    head_held = held


async def set_tracking(on: bool, announce: bool = True) -> tuple[str, bytes | None]:
    if tracker is None:
        return ("no tracker running", None)
    tracker.enabled = on
    if on and body is not None:
        body.stop()   # the tracker owns the head now
    if not on and tracker.tracking:
        tracker.tracking = False
        eyes.tracking_info["tracking"] = False
    if announce:
        print(f"tracking {'on' if on else 'off'}")
    return ("now following the human's face" if on else "stopped following", None)


async def fall_asleep() -> None:
    """Everything that goes with sleep: face tracking off and the head back to center (the robot centers it on
    `asleep` and its servos go quiet once they settle there), then eyes shut and the clock screen."""
    if dancer is not None:
        dancer.stop()
    await stop_pictionary()
    if watcher.active or watcher.reminding:
        watcher.stop()   # "Rocky, sleep" (he doesn't doze off while watching)
    await clear_drawing()
    if body is not None:
        body.stop()
    if tracker is not None and tracker.enabled:
        await set_tracking(False)
    await set_head_held(False)
    await send_to_robot({"type": "pan", "deg": 0})
    await send_to_robot({"type": "tilt", "deg": 0})
    if tracker is not None:
        tracker.note_pose(pan=0, tilt=0)
    await send_to_robot({"type": "asleep", "on": True})


async def wake_up() -> None:
    """Eyes open (the face replaces the clock screen)."""
    await send_to_robot({"type": "asleep", "on": False})


def _sync(coro_fn):
    """Wrap an async ability so the brain's worker thread can call it."""
    def run(args: dict):
        return asyncio.run_coroutine_threadsafe(coro_fn(args), main_loop).result(timeout=15)
    return run


dancer: Dancer | None = None  # created in main()


def start_dance(name: str | None = None) -> str | None:
    """One of his four routines, at random (or by name); it starts once his line is said. The routine's name, or
    None with no body connected to dance."""
    global awake_until
    if dancer is None or (robot_socket is None and not hub_registry.all_clients()):
        return None
    picked = dancer.start(name)
    awake_until = max(awake_until, time.time() + dance_length(picked) + config.AWAKE_SECONDS)   # no dozing mid-dance
    return picked


async def dance() -> tuple:
    """The `dance` ability. Done: nothing more for the model to say about it."""
    picked = start_dance()
    if picked is None:
        return ("No body connected: can't dance right now.", None)
    return (f"Dancing now ({picked}, about {dance_length(picked):.0f} s). Your line before it was enough: say nothing "
            "more, and don't describe the dance.", None, True)


_drawing_task: asyncio.Task | None = None   # a drawing appearing on his face, stroke by stroke
drawing_until = 0.0                         # when the drawing on his face goes (0 = none up)


def fw_at_least(version: str, wanted: tuple[int, ...]) -> bool:
    """Whether firmware `version` ("0.4.4") is `wanted` or later. Unknown counts as older."""
    try:
        return tuple(int(p) for p in version.split(".")) >= wanted
    except ValueError:
        return False


async def _show_drawing(pictures: list, hold: float) -> None:
    """Send the drawing as it appears, then hold it; the robot puts his face back on its own after `hold` s."""
    global drawing_until
    step = config.DRAW_ANIMATE_S / max(len(pictures), 1)
    for i, img in enumerate(pictures):
        if i:
            await asyncio.sleep(step)
        await send_to_robot({"type": "drawing", "xbm": drawing.xbm(img), "ms": int(hold * 1000)})
        drawing_until = time.time() + hold


async def clear_drawing() -> None:
    """His face back now, if a drawing is up (a new question, or bed)."""
    global _drawing_task, drawing_until
    if _drawing_task is not None:
        _drawing_task.cancel()
        _drawing_task = None
    if time.time() < drawing_until:
        await send_to_robot({"type": "drawing", "ms": 0})
    drawing_until = 0.0


def cant_draw() -> str | None:
    """Why there's no face screen to draw on right now, for the model; None when there is."""
    if robot_socket is None:
        return "No body connected: you have no face screen to draw on right now."
    if not fw_at_least(robot_fw, (0, 4, 4)):
        return (f"Your face screen can't show drawings yet: its firmware is {robot_fw or 'old'} and drawing needs "
                "0.4.4. Tell your human to update it.")
    return None


async def put_drawing(subject: str, hold: float, rules: str = "") -> int:
    """Draw `subject` on his face (drawing.py) and keep it up `hold` s. Returns how many strokes it took."""
    global awake_until, _drawing_task
    strokes = await asyncio.get_running_loop().run_in_executor(None, drawing.strokes_for, subject, rules)
    if _drawing_task is not None:
        _drawing_task.cancel()   # straight from the last drawing to this one: no "face back" between (it flashed up)
    awake_until = max(awake_until, time.time() + config.DRAW_ANIMATE_S + hold + config.AWAKE_SECONDS)
    _drawing_task = asyncio.create_task(_show_drawing(drawing.frames(strokes), hold))
    return len(strokes)


async def draw_ability(args: dict) -> tuple:
    """The `draw` ability: the model draws `subject` as strokes and it appears on his face. Done: his line before
    it was the reply."""
    subject = " ".join(str(args.get("subject") or "").split())[:80]
    if not subject:
        return ("Nothing to draw: say what.", None)
    if why := cant_draw():
        return (why, None)
    count = await put_drawing(subject, config.DRAW_HOLD_S)
    return (f"Drawing {subject} on your face now ({count} strokes). Your line before it was enough: say "
            "nothing more, and don't describe the drawing.", None, True)


game = pictionary.Game()
_next_drawing: asyncio.Task | None = None   # the next Pictionary drawing, being drawn while he talks


def _start_next_drawing() -> int:
    """Pick the next secret thing and start drawing it, in the background (he talks meanwhile; the last drawing
    stays up until it's ready). Returns its number in the game."""
    global _next_drawing
    word = game.pick()
    game.drawn(word)

    async def draw() -> None:
        try:
            await put_drawing(word, config.PICTIONARY_HOLD_S, drawing.GAME_RULES)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"  (pictionary: couldn't draw {word}: {e})")
            if game.secret == word:
                game.secret = None

    _next_drawing = asyncio.create_task(draw())
    return game.rounds + 1


async def stop_pictionary() -> None:
    """No game: the next drawing isn't coming, and the score's gone."""
    global _next_drawing
    if _next_drawing is not None:
        _next_drawing.cancel()
        _next_drawing = None
    game.reset()


async def pictionary_ability(args: dict) -> tuple:
    """The `pictionary` ability. He never knows the drawing up now: a guess is checked here (pictionary.judge) and
    only then is he told what it was, with the next drawing already on its way. Anything he knew he'd let slip."""
    action = str(args.get("action") or "start")
    loop = asyncio.get_running_loop()
    if action == "start":
        if why := cant_draw():
            return (why, None)
        await stop_pictionary()
        _start_next_drawing()
        return ("The first drawing is going up on your face. You don't know what it is either: their guesses are "
                "checked for you. Say nothing more now.", None, True)
    secret = game.secret
    if not game.playing or secret is None:
        return ("No drawing is up to guess right now: the game is over. Start a new one if they want to play.", None)
    if action == "hint":
        text = await loop.run_in_executor(None, pictionary.hint, secret, game.hints)
        if not text:
            return ("No hint comes to mind: tell them to look closer at the drawing.", None)
        game.hints.append(text)
        return (f"A hint you can give, in your own words (it won't give the answer away; you still don't know the "
                f"answer): {text}", None)
    if action == "stop":
        line = game.score_line()
        await stop_pictionary()
        await clear_drawing()
        return (f"The game is over. The drawing up was {secret}. Final score: {line}. Tell them in one or two short "
                "lines.", None)
    guess = " ".join(str(args.get("guess") or "").split())[:100]
    right = action == "guess" and bool(guess) and await loop.run_in_executor(None, pictionary.judge, secret, guess)
    game.score(pictionary.RIGHT if right else pictionary.WRONG)
    verdict = (f"Their guess \"{guess}\" is RIGHT: it was {secret}." if right else
               f"Their guess \"{guess}\" is WRONG: it was {secret}." if action == "guess" else
               f"They gave up: it was {secret}.")
    if why := cant_draw():
        line = game.score_line()
        await stop_pictionary()
        return (f"{verdict} Final score: {line}. The game has to end: {why}", None)
    number = _start_next_drawing()
    tell = "right, in your own words" if right else "wrong, and what it was" if action == "guess" else "what it was"
    return (f"{verdict} Score: {game.score_line()}. Drawing {number} is going up on your face now (you don't know "
            f"what it is). In one or two short lines, tell them {tell}, and that the next one is coming.", None)


async def _before_dancing() -> None:
    """The dance has the head: body language stops, face tracking goes off, no held pose."""
    if body is not None:
        body.stop()
    if tracker is not None and tracker.enabled:
        await set_tracking(False, announce=False)
    await set_head_held(False)


async def start_focus(minutes: float | None, announce: bool) -> str:
    """Start a focus session (focus.py), awake. announce: he says so himself (started from the dashboard; by voice,
    the model already has)."""
    global awake_until
    if time.time() >= awake_until:
        awake_until = time.time() + config.AWAKE_SECONDS
        await wake_up()
    if watcher.active or watcher.reminding:
        watcher.stop()   # focus mode has the camera (and his attention) now
    text = focus.start(minutes)
    if announce:
        asyncio.create_task(converse(focus.note("start"), interruptible=False))
    return text


async def focus_ability(args: dict) -> tuple:
    """The `focus_mode` ability: start a focus session. (Nothing he hears reaches the model during one, so stopping
    is "hey Rocky, stop focus" in _handle_heard, or the dashboard.)"""
    try:
        minutes = float(args["minutes"]) if args.get("minutes") is not None else None
    except (TypeError, ValueError):
        minutes = None
    return (await start_focus(minutes, announce=False), None, True)


async def focus_react(event: str) -> None:
    """Focus mode caught you on your phone ("nag"), saw it go down ("praise"), or the time is up ("done"): he says so
    in his own words, and talk nearby doesn't cut him off. Awake for it, so his body language plays (during the
    session he still doesn't answer what's said: _handle_heard)."""
    global awake_until
    feel({"nag": "phone_caught", "praise": "phone_down", "done": "focus_done"}.get(event, ""))
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
    await wake_up()
    if event == "nag" and tracker is not None and not tracker.enabled:
        # Turn to you first: a moment of face tracking, then off again so his body language can play.
        await set_tracking(True, announce=False)
        await asyncio.sleep(config.FOCUS_TURN_S)
        await set_tracking(False, announce=False)
    await converse(focus.note(event), interruptible=False)


def focus_busy() -> bool:
    """He's talking, thinking or dancing: no looks for focus mode now. Talk nearby doesn't count: he isn't answering
    it during a session, and a long chat mustn't hide the phone from him."""
    return thinking or speaking_now() or (dancer is not None and dancer.dancing)


async def watch_ability(args: dict) -> tuple:
    """The `watch_for` ability: watch (watch.py) where the head points now, or stop. Done: his line before it was
    the reply."""
    global watch_pose
    if args.get("stop"):
        return (watcher.stop(), None, True)
    event = " ".join(str(args.get("event") or "").split())[:100]
    question = " ".join(str(args.get("question") or "").split())[:400]
    if not event or not question:
        return ("Say what to watch for: event and question.", None)
    if eyes.latest() is None:
        return ("Your camera has no picture right now, so you can't watch anything.", None)
    if tracker is not None:
        if tracker.enabled:
            await set_tracking(False, announce=False)   # following a face would turn him away from it
        watch_pose = (tracker.pan, tracker.tilt)
    return (watcher.start(event, question, args.get("minutes"), bool(args.get("urgent"))), None, True)


def watch_here(pan: float, tilt: float) -> None:
    """Where the watch looks from now on: the head was moved there on purpose (a look, the dashboard)."""
    global watch_pose
    if watch_pose != (pan, tilt):
        watch_pose = (pan, tilt)
        print(f"watch: now watching at pan {pan:.0f}, tilt {tilt:.0f}")


async def watch_aim() -> None:
    """The head back where it pointed when he started watching, if something turned it since (a look, a dance)."""
    if tracker is None or watch_pose is None or tracker.enabled:
        return
    pan, tilt = watch_pose
    if abs(tracker.pan - pan) < 1 and abs(tracker.tilt - tilt) < 1:
        return
    await send_to_robot({"type": "pan", "deg": pan})
    await send_to_robot({"type": "tilt", "deg": tilt})
    tracker.note_pose(pan=pan, tilt=tilt)
    await asyncio.sleep(config.WATCH_SETTLE_S)


async def watch_react(event: str) -> None:
    """It happened ("found"), you haven't answered ("remind"), or he's giving up ("timeout", "failed"): he says so
    in his own words, awake, and talk nearby doesn't cut him off."""
    global awake_until
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)   # so "thanks!" reaches him without his name
    await wake_up()
    await converse(watcher.note(event), interruptible=False)


main_loop: asyncio.AbstractEventLoop | None = None
ABILITIES = {
    "look": _sync(look),
    "track_face": _sync(lambda args: set_tracking(bool(args.get("on", True)))),
    "dance": _sync(lambda args: dance()),
    "draw": _sync(draw_ability),
    "pictionary": _sync(pictionary_ability),
    "focus_mode": _sync(focus_ability),
    "watch_for": _sync(watch_ability),
    # the computer abilities (computer.py) are plain functions: no event loop, nothing sent to the robot
    **{name: (lambda fn: lambda args: (fn(args), None))(fn) for name, fn in computer.ACTIONS.items()},
    # Smart-home, timers, reminders, calendar, memory, web search, weather, conversions, intercom & tasks
    **build_tool_actions(
        ha_client,
        timer_manager,
        task_tracker,
        weather=weather_client,
        memory=memory_store,
        web_lookup=web_lookup_client,
        reminders=reminder_manager,
        calendar=calendar_client,
        announce_fn=_announce_room_sync,
        user_provider=lambda: active_user_name,
        room_provider=lambda: hub_registry.active_room or config.DEFAULT_ROOM_ID,
    ),
}


# What the screens show from the network (weather, calendar), fetched by screens_loop off the event loop: a
# broadcast must never wait on a calendar server.
_screen_info: dict = {"weather": None, "calendar": []}


def _fetch_screen_info() -> dict:
    """Blocking (network): today's weather and the next day's calendar."""
    info: dict = {"weather": None, "calendar": []}
    try:
        w = weather_client.get_weather()
        if w.get("ok"):
            info["weather"] = {k: w.get(k) for k in ("temp", "unit", "condition", "high", "low", "precip_pct",
                                                      "icon", "location")}
            info["weather"]["days"] = (w.get("days") or [])[1:5]   # the next four, for the mirror
    except Exception as e:
        print(f"  (weather for the screens failed: {e})")
    try:
        info["calendar"] = calendar_client.snapshot()
    except Exception as e:
        print(f"  (calendar for the screens failed: {e})")
    return info


async def screens_loop() -> None:
    """Keep the mirror's weather and calendar fresh: at start, then every ten minutes."""
    global _screen_info
    while True:
        _screen_info = await asyncio.to_thread(_fetch_screen_info)
        await _broadcast_hub_state()
        await asyncio.sleep(600)


async def _broadcast_hub_state() -> None:
    """Push active_room, timers, reminders, calendar, open tasks, presence, mood, and transcript to clients."""
    momentum = task_tracker.momentum_summary()
    soon = time.time() + 24 * 3600
    await hub_registry.broadcast_state_sync({
        "timers": timer_manager.snapshot(),
        "reminders": [r for r in reminder_manager.snapshot() if float(r.get("fire_at") or 0) <= soon],
        "calendar": _screen_info["calendar"],
        "weather": _screen_info["weather"],
        "tasks": task_tracker.snapshot(),
        "presence": presence_manager.snapshot(),
        "mood": mood.snapshot(),
        "emotion": current_emotion,
        "variant": current_variant,
        "last_heard": eyes.last_heard,
        "last_said": eyes.last_said,
        "completed_recent": momentum["completed_recent"],
        "sound": jukebox.status(),
    })


async def _announce_room(target_room: str, message: str) -> None:
    """Intercom broadcast: show spell eye trick + update transcript in target room (or all rooms)."""
    clean = " ".join(message.split()).strip()
    if not clean:
        return
    short_spell = clean[:20].upper()
    env = make_envelope(
        "choreography",
        target_room,
        {"emo": "excited", "trick": "spell", "arg": short_spell, "duration_ms": 300},
    )
    if target_room == "all":
        await hub_registry.broadcast(env)
    else:
        await hub_registry.send_to_room(target_room, env)
    eyes.last_said = f"[{target_room}] {clean}"
    await _broadcast_hub_state()


async def _on_reminder_fire(item: dict, fire_room: str) -> None:
    """Ring a due SQLite alarm or reminder in the user's current active room."""
    global awake_until
    label = item.get("title") or "Reminder"
    kind = item.get("kind") or "reminder"
    print(f"  ({kind} due: {label} -> room={fire_room})")
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
    await wake_up()
    await send_to_robot({"type": "emotion", "name": "excited"})
    feel("timer_done")
    await play_trick("spell", "ALARM!" if kind == "alarm" else label[:18].upper())
    if kind == "alarm":
        # It rings until "stop", "I'm up" or "snooze" (or ALARM_RING_MINUTES), pausing while he talks.
        global _ringing
        sink = _sound_sink()
        if sink is not None:
            _ringing = item
            await jukebox.play(sound.Playing("alarm", "alarm", until=time.time() + config.ALARM_RING_MINUTES * 60), sink)
        spoken = house_voice.alarm_ring(label, time.localtime().tm_hour) if not config.CHARACTER else f"Alarm! {label}."
    else:
        spoken = f"Reminder: {label}."
    await say(spoken)
    await _broadcast_hub_state()


async def reminder_loop() -> None:
    """Check persistent SQLite alarms & reminders every 5 s."""
    while True:
        await asyncio.sleep(5.0)
        try:
            await reminder_manager.check_due()
        except Exception as e:
            print(f"(reminder loop error: {e})")


async def _play_fast_path_trick(fp) -> None:
    """Play a matching eye trick for deterministic Fast-Path intents (timer_start is handled by timer_manager.on_start)."""
    intent = getattr(fp, "intent", "")
    if intent in ("light_on", "light_dim"):
        await play_trick("icon", "bulb")
    elif intent == "light_off":
        await play_trick("icon", "moon")
    elif intent == "climate_temp":
        await play_trick("icon", "sun")
    elif intent == "climate_mode":
        mode = str((getattr(fp, "data", None) or {}).get("hvac_mode", "")).lower()
        await play_trick("icon", "cloud" if mode in ("cool", "off") else "sun")
    elif intent == "timer_cancel":
        await play_trick("icon", "x")
    elif intent == "task_add":
        await play_trick("icon", "check")
    elif intent == "task_complete":
        await play_trick("icon", "star")
    elif intent == "weather":
        icon = str((getattr(fp, "data", None) or {}).get("icon") or "sun")
        await play_trick("icon", icon)
    elif intent == "time_now":
        await play_trick("clock")
    elif intent in ("calendar", "reminder_add"):
        await play_trick("clock")
    elif intent == "reminder_cancel":
        await play_trick("icon", "x")
    elif intent == "convert":
        await play_trick("icon", "gear")
    elif intent == "memory_save":
        await play_trick("icon", "bulb")
    elif intent == "ha_scene":
        await play_trick("icon", "star")
    elif intent == "ha_switch":
        await play_trick("icon", "bolt")
    elif intent == "ha_check":
        await play_trick("scan")


# Where a typed or tapped question came from (room, device type); None: the robot's microphone.
_turn_source: tuple[str, str] | None = None
_BODY_WORDS = {"desk_robot": "the desk robot", "magic_mirror": "the mirror", "dashboard": "the dashboard"}


def speaker_screen():
    """The screen that should say this reply, or None for the robot (or this computer).

    A question typed or heard at a screen with a speaker (the mirror) is answered there. Otherwise, in the active
    room: the robot if it's there, else a screen with a speaker there. (Timers, reminders and unprompted lines go
    to the active room, which follows you around the house.)"""
    if _turn_source is not None:
        room, device = _turn_source
        for c in hub_registry.room_clients(room):
            if c.device_type == device and c.device_type != "desk_robot" and c.has_capability("speaker"):
                return c
    else:
        room = hub_registry.active_room or config.DEFAULT_ROOM_ID
    here = hub_registry.room_clients(room)
    if any(c.device_type == "desk_robot" for c in here):
        return None
    return next((c for c in here if c.device_type != "desk_robot" and c.has_capability("speaker")), None)


def _room_words(room_id: str) -> str:
    return room_id.replace("_", " ").replace("-", " ").strip() or "house"


def where_note() -> str:
    """Which room he's in and which body he's speaking from, so he talks about the right place and only uses the
    robot's camera and head when the robot is there."""
    robot = hub_registry.active_robot()
    robot_room = robot.room_id if robot is not None else None
    if _turn_source is not None:
        room, device = _turn_source
    else:
        room, device = (robot_room or hub_registry.active_room or config.DEFAULT_ROOM_ID), "desk_robot"
    line = f"Where you are: the {_room_words(room)}, asked through {_BODY_WORDS.get(device, 'a screen')}."
    if device != "desk_robot":
        if robot_room == room:
            line += " Your robot body is in this room too."
        elif robot_room:
            line += (f" Your robot body is in the {_room_words(robot_room)}, so no camera, head or drawing here.")
        else:
            line += " Your robot body is not connected, so no camera, head or drawing right now."
    others = sorted({_room_words(c.room_id) for c in hub_registry.all_clients()
                     if c.device_type == "magic_mirror" and c.room_id != room})
    if others:
        line += " You also have a mirror in the " + ", ".join(others) + "."
    return line


GUEST = "a guest"   # what Speakers calls a voice it doesn't know
_speaker_known = False   # this turn's speaker was recognized (or just introduced), not assumed


def _face_here(within_s: float = 6.0) -> str | None:
    """The one person his camera has just seen, if it saw exactly one it knows."""
    now = time.time()
    recent = [n for n, at in faces_seen.items() if now - at < within_s]
    return recent[0] if len(recent) == 1 else None


def _who_is_talking() -> None:
    """Who said what he's answering: their voice if he knows it, else the face in front of him, else the person he
    was just talking to, else the house's human. His memories (and the unlock rule) follow."""
    global active_user_name, speaker_role, _speaker_known, _voice_known
    turn = speakers.heard(_turn_voice)
    name, role, how = turn.name, turn.role, f"voice {turn.score:.2f}" if _turn_voice is not None else "no voice print"
    _speaker_known = turn.known
    if turn.known and _turn_voice is not None and _turn_source is None and turn.name != GUEST:
        _voice_known = (turn.name, time.time())   # on the robot's mic: the face in front of it may be theirs
    if not turn.known and _turn_source is None and (face := _face_here()) is not None:
        name, role, how, _speaker_known = face, "unknown", "face", True   # a face isn't proof enough to unlock a door
    if name != active_user_name:
        print(f"  (talking to {name}: {how})")
    active_user_name, speaker_role = name, role


def _speaker_label() -> str:
    return active_user_name if speakers.active() else config.HUMAN_NAME


def _said_by(question: str) -> str:
    """What the model is given: with more than one person around, who said it (so his history and journal know)."""
    if not speakers.active() or active_user_name == config.HUMAN_NAME:
        return question
    return f"[{active_user_name}] {question}"


def _who_note() -> str:
    """For the model: who is talking, when it isn't simply the house's human."""
    if not speakers.active() or active_user_name == config.HUMAN_NAME:
        return ""
    if active_user_name == GUEST:
        return (f"Who's talking: a voice you don't know (not {config.HUMAN_NAME}, as far as you can tell). Be your "
                "usual self with them; ask their name if it fits. Their lines start with [a guest].")
    return (f"Who's talking: {active_user_name}, not {config.HUMAN_NAME} (you know their voice). Their lines start "
            f"with [{active_user_name}]; what you remember about them is above.")


async def _introductions(said: str) -> bool:
    """"My name is Sam", "who am I?", "learn my voice", "forget my voice": answered here. True if it was one."""
    what = introduction(said, config.ROBOT_NAME.lower())
    if what is None:
        return False
    global active_user_name, speaker_role
    kind, name = what
    ears_on = voice_model is not None
    if kind == "name":
        if name.lower() == config.ROBOT_NAME.lower():
            return False
        result = speakers.introduce(name, _turn_voice)
        if result == "not_you":
            line = f"(Someone just said they are {name}, but the voice is not {name}'s voice as you know it. Say so " \
                   "kindly, in one short line: you won't mix up voices.)"
            plain = f"You don't sound like {name} to me."
        else:
            active_user_name = name
            speaker_role = "household" if (result == "known" and people_book.role(name) == "household") else "unknown"
            if result == "new":
                learning = (" Tell them to keep talking for a bit so you learn their voice." if ears_on else "")
                line = f"({name} just introduced themselves to you for the first time. Greet them by name in one " \
                       f"or two short lines.{learning})"
                plain = f"Nice to meet you, {name}." + (" Keep talking so I learn your voice." if ears_on else "")
            elif result == "again":
                line = f"({name}, someone you know, said their name. Greet them in one short line.)"
                plain = f"Hi, {name}."
            else:
                line = f"({name} said their name and it is their voice. Greet them in one short line.)"
                plain = f"Hi, {name}. I know your voice."
        print(f"  (introduction: {name}: {result})")
    elif kind == "who":
        if not speakers.active():
            line = f"(Someone asked who they are. You don't know anyone's voice yet; you assume {config.HUMAN_NAME}. " \
                   "Say so in one short line, and that they can tell you their name.)"
            plain = f"I think you're {config.HUMAN_NAME}, but I don't know voices yet. Tell me your name."
        elif _speaker_known and active_user_name != GUEST:
            line = f"(Someone asked who they are. You know them: {active_user_name}. Say so in one short line.)"
            plain = f"You're {active_user_name}."
        elif active_user_name == GUEST:
            line = "(Someone asked who they are. You don't know their voice. Say so, and ask their name, in one line.)"
            plain = "I don't know your voice yet. What's your name?"
        else:
            line = "(Someone asked who they are, too briefly for you to tell by voice. Ask them to say a whole " \
                   "sentence, in one short line.)"
            plain = "Say a whole sentence and I'll tell you."
    elif kind == "learn":
        if not ears_on:
            line = "(Someone asked you to learn their voice, but voice recognition is off. Say so in one line.)"
            plain = "My voice memory is off right now."
        elif active_user_name == GUEST or not _speaker_known:
            line = "(Someone asked you to learn their voice. Ask them their name first, in one short line.)"
            plain = "Tell me your name first: say \"my name is\" and your name."
        else:
            speakers.enrolling = (active_user_name, time.time() + 300, 4)
            line = f"({active_user_name} asked you to learn their voice. Tell them to keep talking to you for a bit, " \
                   "in one short line.)"
            plain = "Keep talking to me for a bit and I'll learn it."
    else:   # forget
        if active_user_name == GUEST or not _speaker_known or not people_book.count(active_user_name, "voice") \
                and not people_book.count(active_user_name, "face"):
            line = "(Someone asked you to forget their voice; you don't know it. Say so in one short line.)"
            plain = "I don't know your voice."
        else:
            n = people_book.forget(active_user_name)
            speakers.current = None
            print(f"  (forgot {n} prints of {active_user_name})")
            line = f"(You just forgot {active_user_name}'s voice and face, as they asked. Say so in one short line.)"
            plain = f"Done: I've forgotten your voice and face, {active_user_name}."
    if config.ROUTINES_IN_HIS_WORDS and brain is not None:
        await converse(line + " Use no abilities.", interruptible=False)
    else:
        await say(plain)
    return True


def _human_spoke() -> None:
    """Someone talked to him: count it for the relationship, and note a first talk today or a milestone for his
    hello. The note waits for a reply from the model: a quick "lights on" first thing doesn't use it up."""
    global _hello_due, _last_human_at, _sent_to_sleep
    _sent_to_sleep = False
    _who_is_talking()
    if _turn_source is not None:   # you're where you asked: timers and unprompted lines follow you there
        hub_registry.set_active_room(_turn_source[0])
    elif (robot := hub_registry.active_robot()) is not None:
        hub_registry.set_active_room(robot.room_id)
    if _hello_due is not None and time.time() - _last_human_at > 4 * 3600:
        _hello_due = None   # an old one: the moment has passed
    _last_human_at = time.time()
    if active_user_name == GUEST:
        return   # someone he doesn't know: no relationship to count
    try:
        info = memory_store.note_talk(active_user_name)
    except Exception as e:   # his memory isn't worth a dropped question
        print(f"  (relationship note failed: {e})")
        return
    if info["first_today"] or info["milestone"]:
        _hello_due = info


def _today_note() -> str:
    """For his context: a hello first, if this is the first talk today. Used up by the reply it goes into."""
    global _hello_due
    g, _hello_due = _hello_due, None
    if g is None:
        return ""
    parts = []
    if g["first_today"] and not speaking_up.first_today(time.time()):
        g = {**g, "first_today": False}   # he already said hello when you turned up
    if g["first_today"]:
        speaking_up.mark_greeted(time.time())
        hour = time.localtime().tm_hour
        part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        parts.append(f"This is the first time you and {g['name']} talk today, and it is {part}. Before your "
                     "answer, a short hello your own way (a few words, not a speech).")
        if g.get("since_last") and g["since_last"] > 3 * 86400:
            parts.append(f"You have not talked in {int(g['since_last'] // 86400)} days. You noticed.")
    if g.get("milestone"):
        parts.append(f"Today is a milestone: {g['milestone']}. Mention it once, proud and short.")
    return " ".join(parts)


async def journal_loop() -> None:
    """When a conversation winds down (he's dozed off and nobody has talked for a minute), write it up."""
    while True:
        await asyncio.sleep(20)
        if brain is None or journal.busy or not config.JOURNAL:
            continue
        now = time.time()
        if now < awake_until + 20 or now - _last_human_at < 60 or not journal.pending(brain.history):
            continue
        journal.busy = True
        try:
            saved = await asyncio.to_thread(
                journal.write, brain.client, config.MODEL, list(brain.history), robot=config.ROBOT_NAME,
                human=active_user_name, room_id=hub_registry.active_room or config.DEFAULT_ROOM_ID,
                extra_body=getattr(brain, "_extra", None))
            if saved:
                print(f"  (journal: {json.dumps(saved, ensure_ascii=False)})")
        except Exception as e:
            print(f"  (journal skipped: {e})")
        finally:
            journal.busy = False


def _someone_here(now: float) -> bool:
    """Someone is around: talking to him lately, in front of his camera, or on a room's presence sensor."""
    if now - _last_human_at < 600:
        return True
    if perception is not None and config.PERCEPTION:
        p = perception.summary()
        if p.get("live") and p.get("people"):
            return True
    return any(r.get("occupied") for r in presence_manager.snapshot().values())


def _initiative_state(now: float) -> initiative.State:
    room = hub_registry.active_room or config.DEFAULT_ROOM_ID
    return initiative.State(
        now=now, hour=time.localtime(now).tm_hour, sent_to_sleep=_sent_to_sleep, focus=focus.active,
        busy=thinking or speaking_now() or game.playing or watcher.active,
        since_human_s=now - _last_human_at, present=_someone_here(now), muted=proactive_engine.is_muted(room))


def _morning_brief() -> tuple[str, str]:
    """Today's weather and the next thing on the calendar, for a first hello (blocking: network)."""
    weather = next_event = ""
    try:
        w = weather_client.get_weather()
        if w.get("ok"):
            weather = w["summary"]
    except Exception:
        pass
    try:
        ev = calendar_client.next_event() if calendar_client.configured else None
        if ev and ev["start"].date() == datetime.date.today():
            next_event = f"{ev['summary']} at {ev['time_str']}"
    except Exception:
        pass
    return weather, next_event


async def _speak_up(kind: str, prompt: str) -> None:
    global awake_until
    speaking_up.spoke(kind, time.time())
    print(f"  (speaking up: {kind})")
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)   # so an answer reaches him without his name
    await wake_up()
    await converse(prompt, interruptible=True)


_weather_checked = 0.0


async def initiative_tick(now: float | None = None) -> str | None:
    """One look at whether something is worth a word. Returns what he spoke up about, or None."""
    global _weather_checked, active_user_name
    now = time.time() if now is None else now
    s = _initiative_state(now)
    away = speaking_up.arrival(s.present, now)
    if away is not None and speaking_up.may("arrival", s):
        first = speaking_up.first_today(now)
        weather, next_event = await asyncio.to_thread(_morning_brief) if first else ("", "")
        if first:
            speaking_up.mark_greeted(now)
        who = _face_here(15)
        if who is not None and who != active_user_name:   # he saw who came in
            print(f"  (that's {who})")
            active_user_name = who
        await _speak_up("arrival", initiative.arrival_prompt(active_user_name, away, first, weather, next_event))
        return "arrival"
    if s.present and speaking_up.may("follow_up", s):
        due = memory_store.due_follow_ups(now=now, user_name=active_user_name)
        if due:
            memory_store.resolve_memory(due[0]["id"])   # asked once, whatever the answer
            await _speak_up("follow_up", initiative.follow_up_prompt(active_user_name, due[0]["content"]))
            return "follow_up"
    if config.PROACTIVE and now - _weather_checked > 2700:
        _weather_checked = now
        w = await asyncio.to_thread(weather_client.get_weather)
        if w.get("ok") and speaking_up.rain_turned(w.get("precip_pct"), now) and s.present \
                and speaking_up.may("weather", s):
            await _speak_up("weather", initiative.weather_prompt(w["summary"]))
            return "weather"
    return None


async def initiative_loop() -> None:
    """Now and then something is worth a word without being asked (brain/initiative.py decides)."""
    while True:
        await asyncio.sleep(15)
        if brain is None:
            continue
        try:
            await initiative_tick()
        except Exception as e:
            print(f"  (initiative check failed: {e})")


def _build_brain_context() -> str:
    """Inject persisted memory, user profile, mood vector, time-of-day mode, task momentum, and guest mode."""
    parts = [
        where_note(),
        memory_store.build_context_prompt(
            task_tracker=task_tracker,
            active_user=active_user_name,
            mood=mood.now(),
            today_note=_today_note(),
        )
    ]
    who = _who_note()
    if who:
        parts.append(who)
    guest_overlay = guest_modes.prompt_overlay()
    if guest_overlay:
        parts.append(guest_overlay)
    return "\n\n".join(p for p in parts if p)


_turn_lock_loop: asyncio.AbstractEventLoop | None = None
_turn_lock: asyncio.Lock | None = None


def _get_turn_lock() -> asyncio.Lock:
    """Serialize voice and dashboard turns so they never clobber _turn_source / _turn_voice."""
    global _turn_lock, _turn_lock_loop
    loop = asyncio.get_running_loop()
    if _turn_lock is None or _turn_lock_loop is not loop:
        _turn_lock = asyncio.Lock()
        _turn_lock_loop = loop
    return _turn_lock


async def _handle_text_command(cmd_text: str, room_id: str, device_type: str = "dashboard") -> None:
    """Handle tap-to-talk or typed dashboard commands via Guest Mode, Fast Path, else LLM."""
    global _turn_source, _turn_voice
    async with _get_turn_lock():
        _turn_source = (room_id, device_type)
        _turn_voice = None
        try:
            await _answer_text_command(cmd_text, room_id)
        finally:
            _turn_source = None
            _turn_voice = None


async def _answer_text_command(cmd_text: str, room_id: str) -> None:
    global awake_until
    _human_spoke()
    for event in events_in_words(cmd_text):
        feel(event)
    if await _introductions(cmd_text):
        return
    if await _quick_answer(cmd_text, room_id, via="web/"):
        return
    if guest_modes.active_mode:
        guest_modes.record_turn()
    await converse(_said_by(cmd_text), interruptible=False)
    await _broadcast_hub_state()


# ── Music and sleep sounds (brain/sound.py) ─────────────────────────────────────────────────────────────────────
_ringing: dict | None = None   # the alarm ringing now (a reminders row), for "snooze" and "stop"
_voice_on = None   # where his voice is playing right now: "robot", a screen's websocket, "computer", or None


class RobotSink(sound.Sink):
    """The robot's speaker: the same frames as his voice, flagged as music so it keeps listening (firmware 0.5)."""

    name = "robot"

    async def start(self, playing, volume) -> None:
        await send_to_robot({"type": "speak_begin", "bytes": 0, "music": True})

    async def frame(self, pcm: bytes) -> None:
        if robot_socket is not None:
            await robot_socket.send(b"\x01" + pcm)

    async def stop(self) -> None:
        if _voice_on != "robot":   # his voice owns the speaker now: leave it be
            await send_to_robot({"type": "abort_audio"})

    def alive(self) -> bool:
        return robot_socket is not None


class ScreenSink(sound.Sink):
    """A mirror's or dashboard's speaker (web/app.js): radio by its URL, sleep sounds as 0x04 frames. The page lowers
    it while he talks there."""

    plays_urls = True

    def __init__(self, client) -> None:
        self.client = client
        self.name = f"{client.room_id.replace('_', ' ')} " + ("mirror" if client.device_type == "magic_mirror" else "screen")

    async def start(self, playing, volume) -> None:
        pcm = not (playing.kind == "radio")
        await self.client.send_json(make_envelope("sound_play", self.client.room_id, {
            **playing.to_dict(), "url": "" if pcm else playing.url, "pcm": pcm, "rate": sound.RATE, "volume": volume}))

    async def frame(self, pcm: bytes) -> None:
        await self.client.websocket.send(b"\x04" + pcm)

    async def stop(self) -> None:
        await self.client.send_json(make_envelope("sound_stop", self.client.room_id, {}))

    async def volume(self, level: float) -> None:
        await self.client.send_json(make_envelope("sound_volume", self.client.room_id, {"volume": level}))

    def alive(self) -> bool:
        return hub_registry.get_by_ws(self.client.websocket) is not None


jukebox = sound.Jukebox(voice_busy=lambda sink: isinstance(sink, RobotSink) and _voice_on == "robot",
                        on_change=lambda: _broadcast_hub_state())
sound.STATIONS.update(config.RADIO_STATIONS)
jukebox.volume = config.MUSIC_VOLUME


def _sound_sink() -> sound.Sink | None:
    """Where music goes: the screen you asked (or the room you're in, when the robot isn't there), else the robot."""
    screen = speaker_screen()
    if screen is not None:
        return ScreenSink(screen)
    if robot_socket is not None:
        return RobotSink()
    return None


async def _sound_request(cmd: dict, room_id: str) -> dict:
    """The fast path's music, sleep-sound and ringing-alarm commands (see FastPathRouter._try_sound)."""
    global _ringing
    action = cmd.get("action")
    if action == "play":
        sink = _sound_sink()
        if sink is None:
            return {"ok": False, "error": "no_speaker"}
        kind, name = cmd["kind"], cmd["name"]
        url = (cmd.get("url") or sound.STATIONS[name]["url"]) if kind == "radio" else ""
        if kind == "radio" and not sink.plays_urls and not sound.have_ffmpeg():
            return {"ok": False, "error": "no_ffmpeg"}
        seconds = cmd.get("seconds") or (config.SLEEP_SOUNDS_MINUTES * 60 if kind == "sleep" else 0)
        await jukebox.play(sound.Playing(kind, name, url, time.time() + seconds if seconds else 0.0,
                                         label=str(cmd.get("label") or "")), sink)
        return {"ok": True, **(jukebox.status() or {}), "seconds": seconds}
    if action == "snooze":
        item, _ringing = _ringing, None
        if jukebox.now is None or jukebox.now.kind != "alarm":
            return {"ok": False}
        await jukebox.stop()
        seconds = float(cmd.get("seconds") or 9 * 60)
        title = (item or {}).get("title") or "Alarm"
        rec = await asyncio.to_thread(reminder_manager.add_reminder, title, time.time() + seconds, kind="alarm",
                                      room_id=room_id)
        await _broadcast_hub_state()
        return {"ok": True, "seconds": seconds, "until_str": rec["fire_time_str"]}
    if action == "stop":
        item = _ringing if (jukebox.now is not None and jukebox.now.kind == "alarm") else None
        _ringing = None
        res = {"ok": await jukebox.stop()}
        if item is not None and item.get("next_str"):
            res["next_str"] = item["next_str"]    # a repeating alarm: when it's back
        return res
    if action == "resume":
        ok = await jukebox.resume()
        return {"ok": ok, **(jukebox.status() or {})}
    if action == "volume":
        if jukebox.now is None:
            return {"ok": False}
        level = float(cmd["level"]) if cmd.get("level") is not None else jukebox.volume + float(cmd.get("delta", 0))
        return {"ok": True, "volume": await jukebox.set_volume(level)}
    status = jukebox.status()
    return {"ok": status is not None, **(status or {})}


def _sound_request_sync(cmd: dict, room_id: str) -> dict:
    """For the fast path, which runs on a worker thread: do it on the event loop and wait for the answer."""
    if main_loop is None or not main_loop.is_running():
        return {"ok": False, "error": "no_speaker"}
    return asyncio.run_coroutine_threadsafe(_sound_request(cmd, room_id), main_loop).result(timeout=15)


async def _quick_answer(question: str, room_id: str, via: str = "") -> bool:
    """Party modes ("start DJ mode") and the fast path (lights, timers, lists...): answered without the model.
    The fast path runs on a worker thread: Home Assistant or the weather service taking seconds to answer must not
    freeze his face, his ears and every screen meanwhile. Returns whether it answered."""
    global awake_until
    gm = guest_modes.detect_command(question)
    if gm is not None:
        action, mode = gm
        if action == "stop":
            ended = guest_modes.stop()
            reply = f"Wrapped up {ended.replace('_', ' ')} mode." if ended else "No party mode is running."
        else:
            reply = guest_modes.activate(mode, room_id=room_id)["intro"]
            await send_to_robot({"type": "emotion", "name": "excited"})
        print(f"{config.ROBOT_NAME} [{via}party mode]: {reply}")
        eyes.last_said = reply
        await _broadcast_hub_state()
        await say(reply)
        awake_until = time.time() + config.AWAKE_SECONDS
        return True
    fp = await asyncio.to_thread(fast_path_router.try_handle, question, room_id=room_id)
    if fp is None:
        return False
    if fp.intent == "routine":
        await _routine_done(fp)
        return True
    fp.reply = _in_his_words(fp, question)
    print(f"{config.ROBOT_NAME} [{via}fast-path/{fp.intent}, {fp.elapsed_ms:.1f}ms]: {fp.reply}")
    eyes.last_said = fp.reply
    feel("emotion:" + fp.emotion)
    await send_to_robot({"type": "emotion", "name": fp.emotion})
    await _play_fast_path_trick(fp)
    await _broadcast_hub_state()
    await say(fp.reply)
    awake_until = time.time() + config.AWAKE_SECONDS
    return True


async def _routine_done(fp) -> None:
    """A routine ran (brain/routines.py): he tells you about it in his own words, then sleeps if it's bedtime."""
    global awake_until, _sent_to_sleep
    data = fp.data
    print(f"{config.ROBOT_NAME} [routine/{data['routine']}, {fp.elapsed_ms:.0f}ms]: done {data['done']}"
          + (f", couldn't {data['failed']}" if data["failed"] else ""))
    await _broadcast_hub_state()
    if config.ROUTINES_IN_HIS_WORDS and brain is not None:
        await converse(data["prompt"], interruptible=False)
    else:
        eyes.last_said = fp.reply
        await send_to_robot({"type": "emotion", "name": fp.emotion})
        await say(fp.reply)
    if data.get("sleep"):
        _sent_to_sleep = True
        if tracker is not None and tracker.enabled:
            await set_tracking(False)
        await send_to_robot({"type": "emotion", "name": "sleepy"})
        await fall_asleep()
        awake_until = 0.0
    else:
        awake_until = time.time() + config.AWAKE_SECONDS


async def presence_loop() -> None:
    """Poll Home Assistant mmWave/motion presence sensors and sleep idle rooms."""
    while True:
        await asyncio.sleep(config.PRESENCE_POLL_S)
        try:
            await presence_manager.poll_home_assistant(ha_client)
        except Exception as e:
            print(f"(presence poll error: {e})")


def _in_his_words(fp, question: str = "") -> str:
    """A quick home reply the way Rocky says it (brain/house_voice.py); a dashboard character keeps the plain line.
    It goes into his history too, so he knows what he just did."""
    reply = fp.reply if config.CHARACTER else house_voice.voice(fp.intent, fp.data, fp.reply, fp.emotion)
    if brain is not None:
        brain.remember_exchange(question, reply, fp.emotion)
    return reply


async def _on_timer_fire(rec, fire_room: str) -> None:
    """Announce a finished timer in the user's current active room (room-to-room handoff)."""
    global awake_until
    print(f"  (timer done: {rec.label} -> room={fire_room})")
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
    await hub_registry.send_to_room(
        fire_room,
        make_envelope("choreography", fire_room, {"emo": "excited", "pan": 0, "tilt": 10, "duration_ms": 300}),
    )
    await wake_up()
    await send_to_robot({"type": "emotion", "name": "excited"})
    feel("timer_done")
    await play_trick("spell", "TIME'S UP")
    await say(house_voice.timer_done(rec.label) if not config.CHARACTER else f"Time's up! Your {rec.label} is done.")
    await _broadcast_hub_state()


# ── Settings (server/settings.json, edited in the dashboard) ─────────────────

current_settings: dict = settings.defaults()
_TUNE_SECTION = {"VAD_THRESHOLD": "listening", "TURN_THRESHOLD": "listening", "TURN_MAX_SILENCE": "listening",
                 "TTS_LEVEL": "voice", "TTS_HIGHPASS_HZ": "voice", "TTS_PRESENCE_DB": "voice"}


def apply_settings(s: dict) -> None:
    """Make the brain match the settings file (everything except your name, which needs a restart). The mic
    choice is taken here; reload_settings() switches the mic itself."""
    global current_settings, speaker_volume, speaker_out
    current_settings = s
    r = s["rocky"]
    config.AWAKE_SECONDS = r["awake_seconds"]
    speaker_volume = r["volume"]
    speaker_out = r["speaker_out"]
    config.MIC_SOURCE = {"computer": "mac"}.get(r["mic"], r["mic"])
    config.MIC_DEVICE = r["mic_device"] or os.environ.get("MIC_DEVICE") or None
    config.CAMERA_ROTATE = r["camera_rotate"]
    config.BODY_LANGUAGE = r["body_language"]
    v = s["vision"]
    h = s.get("home") or {}
    weather_client.configure(lat=h.get("lat"), lon=h.get("lon"), unit=h.get("unit"))
    config.VISION_EVERY_QUESTION = v["every_question"]
    config.SNAPSHOT_SIZE = "" if v["snapshot"] == "off" else v["snapshot"]
    config.PERCEPTION = v["perception"]
    config.GESTURE_REACTIONS = v["gestures"]
    computer.controller.configure(s["computer"])
    config.CAMERA_STREAM_SIZE = v["stream"]
    if perception is not None:
        perception.enabled = config.PERCEPTION
    for sec in ("listening", "voice"):
        for key, value in s[sec].items():
            if value is not None:
                setattr(config, key, value)
    if ears is not None:
        ears.apply_config()


def persist(section: str, key: str, value) -> None:
    """A change made on the dashboard's live controls: keep it for next time too."""
    global current_settings
    try:
        current_settings = settings.update({section: {key: value}})
    except (OSError, ValueError) as e:
        print(f"(couldn't save {section}.{key}: {e})")


async def reload_settings() -> None:
    """The launcher saved the settings file: apply it and send the robot its part."""
    apply_settings(settings.load())
    await switch_mic()
    await send_to_robot(settings.robot_payload(current_settings))
    await send_face_pack()
    await send_to_robot({"type": "volume", "level": speaker_volume})
    await send_to_robot({"type": "stream", "on": True, "fps": config.CAMERA_FPS, "size": config.CAMERA_STREAM_SIZE})
    print("settings: reloaded from settings.json")


async def switch_mic() -> None:
    """Open the computer input the settings name (if it changed), pick robot or computer, and tell the robot
    whether to stream its mic."""
    if ears is not None and ears.device != config.MIC_DEVICE:
        name = await asyncio.get_running_loop().run_in_executor(None, ears.set_device, config.MIC_DEVICE)
        print(f"computer mic: \"{name}\"" + (f" (\"{ears.device_missing}\" isn't plugged in: using the default "
                                              f"until it is)" if ears.device_missing else ""))
    pick_mic_source()
    await update_robot_mic()


async def update_robot_mic() -> None:
    """The robot streams its mic only while it's the one being listened to (it's WiFi and heat for nothing
    otherwise). Listening off: whatever the setting allows, so `listen` finds it running."""
    if robot_socket is None:
        return
    on = ears.source == "robot" if ears is not None else config.MIC_SOURCE in ("auto", "robot")
    await send_to_robot({"type": "mic", "on": on})


async def mic_watch() -> None:
    """A chosen computer input that wasn't plugged in: look for it again every 10 s (between turns: reopening
    drops a moment of sound), and switch to it once it's there."""
    while True:
        await asyncio.sleep(10)
        if ears is None or not ears.device_missing or ears.hearing or ears.transcribing:
            continue
        await asyncio.get_running_loop().run_in_executor(None, ears.set_device, ears.device)
        if not ears.device_missing:
            print(f"computer mic: \"{ears.device_name}\" is plugged in now")
            pick_mic_source()
            await update_robot_mic()


async def send_face_pack() -> None:
    """The face pack picked in the dashboard (Rocky's own if it's missing); the robot keeps it in flash."""
    global _look_counts
    _look_counts = None   # it may have changed: count its looks again
    _, pack = faces.load_or_default(current_settings["face"]["pack"])
    await send_to_robot(faces.robot_message(pack))


def wants_camera(question: str) -> bool:
    """Does the question sound like it's about what Rocky can see? (config.CAMERA_WORDS, as whole words)"""
    q = " " + normalize(question) + " "
    return any(f" {w} " in q for w in config.CAMERA_WORDS)


# ── Speaking ─────────────────────────────────────────────────────────────────

class Timeline:
    """Stage times of one reply, measured from the end of the human's speech."""

    ORDER = ("heard", "picture", "face", "first sentence", "first audio", "speaking", "done")

    def __init__(self, t0: float) -> None:
        self.t0 = t0
        self.marks: dict[str, float] = {}

    def mark(self, name: str) -> None:
        self.marks.setdefault(name, time.time())

    def report(self) -> None:
        parts = [f"{n} {self.marks[n] - self.t0:.2f}s" for n in self.ORDER if n in self.marks]
        if parts:
            print("  timing (after your last word): " + " · ".join(parts))


class SpeechTrack:
    """Where his voice is in the reply right now, so the dashboard can show his words as he says them.

    Positions count bytes of the reply's audio (16 kHz 16-bit: 32000 a second). The voice thread records where
    each sentence starts and ends; the playback side pins the audible position to the clock and says how much the
    speaker has been given, so a speaker that ran dry (the voice falling behind) doesn't count as still talking."""

    RATE = 32000
    STEP = 1280                                # bytes per loudness reading (40 ms)

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.lines: list[list] = []            # [text, start byte, end byte or None while it's being voiced]
        self.made = 0                          # bytes of audio voiced so far
        self.given = 0                         # bytes handed to the speaker so far
        self.anchor = (0, float("inf"))        # (byte, time.time()) the audible position was last pinned at
        self.levels: list[float] = []          # loudness (RMS) of each STEP voiced, for the dashboard's hearing strip
        self._part = b""                       # voiced audio short of a whole STEP

    # the voice thread
    def begin(self, text: str) -> None:
        with self.lock:
            self.lines.append([text, self.made, None])

    def voiced(self, chunk: bytes) -> None:
        import numpy as np
        with self.lock:
            self.made += len(chunk)
            data = self._part + chunk
            whole = len(data) - len(data) % self.STEP
            self._part = data[whole:]
        if whole:
            a = np.frombuffer(data[:whole], dtype=np.int16).astype(np.float32) / 32768.0
            rms = np.sqrt(np.mean(a.reshape(-1, self.STEP // 2) ** 2, axis=1))
            with self.lock:
                self.levels.extend(rms.tolist())

    def end(self) -> None:
        with self.lock:
            if self.lines and self.lines[-1][2] is None:
                self.lines[-1][2] = self.made

    # the playback side
    def _pos(self, now: float) -> float:
        b, t = self.anchor
        return min(self.given, b + max(0.0, now - t) * self.RATE)

    def play_from(self, byte: int, at: float, given: int) -> None:
        """Audio from `byte` becomes audible at time `at`; the speaker has `given` bytes in all."""
        with self.lock:
            self.anchor = (byte, at)
            self.given = given

    def gave(self, given: int) -> None:
        """The speaker now has `given` bytes. If it had run dry it picks up again from here, now."""
        with self.lock:
            now = time.time()
            if self.given and self._pos(now) >= self.given:
                self.anchor = (self.given, now)
            self.given = given

    def level(self, window: float = 0.25) -> float:
        """How loud his voice is right now, 0..1: the last `window` s of what's audible, against the loudness the
        voice is held to (TTS_LEVEL), so a normal word sits mid-strip and pauses drop to nothing."""
        with self.lock:
            end = int(self._pos(time.time()) // self.STEP)
            got = self.levels[max(0, end - round(window * self.RATE / self.STEP)):end]
        if not got:
            return 0.0
        return min(1.0, math.sqrt(sum(x * x for x in got) / len(got)) / (2 * config.TTS_LEVEL))

    def snapshot(self) -> dict:
        level = self.level()
        with self.lock:
            r = self.RATE
            return {"lines": [[t, s / r, None if e is None else e / r] for t, s, e in self.lines],
                    "pos": round(self._pos(time.time()) / r, 3), "given": round(self.given / r, 3),
                    "level": round(level, 3)}


speech_now: SpeechTrack | None = None   # the reply being spoken (for the dashboard), None when he's quiet


class SpokenReply:
    """One reply in flight, as a three-stage pipeline:
    brain thread (model → sentences) → voice thread (Fish → PCM) → the speaker.

    Each stage hands off through a queue, so the first sentence is being
    voiced while the model writes the second, and audio plays while the
    voice is still generating."""

    BREAK = b""  # marks a sentence boundary in the audio queue

    def __init__(self, loop: asyncio.AbstractEventLoop, timeline: Timeline) -> None:
        self.loop = loop
        self.tl = timeline
        self.started = False             # his voice has started (or there will be none)
        self.emotion = "neutral"         # the reply's emotion, once the model has said it
        self.felt: set[str] = set()      # emotions this reply has moved his mood with
        self.tagged = False              # the reply asks for an eye trick itself ([icon:bulb]...)
        self.leveler = mouth.Leveler()  # one per reply: steady loudness across its sentences
        self.sentences: queue.Queue[str | None] = queue.Queue()
        self.audio: queue.Queue[bytes | None] = queue.Queue()
        self.cancel = threading.Event()
        self.spoken: list[str] = []
        self.pcm: list[bytes] = []
        self.track = SpeechTrack()

    @property
    def text(self) -> str:
        return " ".join(self.spoken)

    def think_and_speak(self, question: str, jpeg: bytes | None, camera_wanted: bool = False, notes: str = "",
                        passive: bool = False) -> None:
        if voice_backend is not None and voice_backend.name == "realtime" and getattr(voice_backend, "configured", False):
            threading.Thread(target=self._realtime_stream, args=(question, jpeg, camera_wanted, notes, passive), daemon=True).start()
            return
        threading.Thread(target=self._think, args=(question, jpeg, camera_wanted, notes, passive), daemon=True).start()
        threading.Thread(target=self._voice, daemon=True).start()

    def _realtime_stream(self, question: str, jpeg: bytes | None, camera_wanted: bool, notes: str, passive: bool) -> None:
        assert voice_backend is not None
        try:
            for item in voice_backend.stream_reply(
                question,
                jpeg=jpeg,
                on_emotion=self._on_emotion,
                on_sentence=lambda s: self.spoken.append(mouth.without_cues(s)),
                cancelled=self.cancel,
                camera_wanted=camera_wanted,
                notes=notes,
                passive=passive,
            ):
                if self.cancel.is_set():
                    break
                if item.is_break:
                    self.track.end()
                    self.audio.put(self.BREAK)
                elif item.pcm:
                    if not self.pcm:
                        self.tl.mark("first audio")
                    self.pcm.append(item.pcm)
                    self.track.voiced(item.pcm)
                    self.audio.put(item.pcm)
        except Exception as e:
            print(f"(realtime voice error: {e})")
        finally:
            self.audio.put(None)

    def speak_fixed(self, text: str) -> None:
        """A canned line: no brain involved."""
        self.spoken.append(text)
        self.sentences.put(text)
        self.sentences.put(None)
        threading.Thread(target=self._voice, daemon=True).start()

    def _on_emotion(self, name: str) -> None:
        # Called from the brain thread as soon as the reply's emotion is known.
        if self.cancel.is_set():
            return
        self.emotion = name
        if name not in self.felt:
            self.felt.add(name)
            feel("emotion:" + name)
        self.tl.mark("face")
        asyncio.run_coroutine_threadsafe(send_to_robot({"type": "emotion", "name": name}), self.loop)

    def _think(self, question: str, jpeg: bytes | None, camera_wanted: bool, notes: str, passive: bool) -> None:
        gen = brain.reply(question, jpeg, on_emotion=self._on_emotion, cancelled=self.cancel,
                          camera_wanted=camera_wanted, notes=notes, passive=passive)
        try:
            for sentence in gen:
                if self.cancel.is_set():
                    break
                spoken_sentence, cues = parse_stage_directions(sentence)
                if any("trick" in c.payload for c in cues):
                    self.tagged = True
                for c in cues:   # an [emo:...] tag: the same look on the robot and the web faces
                    if "emo" in c.payload and c.payload["emo"] in config.EMOTIONS and "v" not in c.payload:
                        c.payload["v"] = choose_look(c.payload["emo"])
                if cues:
                    target_room = hub_registry.active_room or config.DEFAULT_ROOM_ID
                    est_dur = max(0.3, len(spoken_sentence.split()) * 0.35)
                    asyncio.run_coroutine_threadsafe(
                        emit_timed_choreography(
                            hub_registry,
                            target_room,
                            cues,
                            duration_s=est_dur,
                            cancel_event=self.cancel,
                        ),
                        self.loop,
                    )
                if not spoken_sentence:
                    continue
                if not self.spoken:
                    self.tl.mark("first sentence")
                self.spoken.append(mouth.without_cues(spoken_sentence))   # the page shows his words, not stage tags
                print(f"{config.ROBOT_NAME} [{brain.emotion}]: {spoken_sentence}")
                self.sentences.put(spoken_sentence)
        except Interrupted:
            pass
        except Exception as e:  # never let a brain hiccup kill the server
            print(f"(brain error: {e})")
        finally:
            gen.close()  # drops the question from his memory if we bailed early
            self.sentences.put(None)

    def _voice(self) -> None:
        try:
            while (sentence := self.sentences.get()) is not None:
                if self.cancel.is_set():
                    continue
                self.track.begin(mouth.without_cues(sentence))
                for chunk in mouth.stream(sentence, self.leveler):
                    if self.cancel.is_set():
                        break
                    if not self.pcm:
                        self.tl.mark("first audio")
                    self.pcm.append(chunk)
                    self.track.voiced(chunk)
                    self.audio.put(chunk)
                self.track.end()
                self.audio.put(self.BREAK)
        except Exception as e:
            print(f"(voice error: {e})")
        finally:
            self.audio.put(None)

    async def _next(self) -> bytes | None:
        return await self.loop.run_in_executor(None, self.audio.get)

    async def play(self, interruptible: bool = True) -> bool:
        """Send the audio to the speaker as it arrives. Until the first audio
        is ready the human can cancel the whole reply by talking again;
        returns False in that case. During playback, an incoming `barge_in`
        event invokes `abort_playback()` to stop audio immediately."""
        get = asyncio.ensure_future(self._next())
        while not get.done():
            if self.cancel.is_set() or (interruptible and (speech_started.is_set() or (ears is not None and ears.talking))):
                self._abort()
                await get
                return False
            await asyncio.wait({get}, timeout=0.05)
        first = get.result()
        self.started = True
        if first is None or self.cancel.is_set():
            return not self.cancel.is_set()  # nothing to say (or aborted)
        global speech_now
        if ears is not None:
            ears.muted.set()
        speech_now = self.track
        if body is not None:
            body.speaking(current_emotion)   # the reply's emotion is on his face by now
        playback_token = barge_in_controller.register_playback(self.abort_playback, room_id=hub_registry.active_room)
        global _voice_on
        try:
            screen = speaker_screen()
            if screen is not None:
                _voice_on = screen.websocket
                await self._play_screen(first, screen)
            elif robot_socket is not None and speaker_out == "robot":
                _voice_on = "robot"
                await self._play_robot(first)
            else:
                _voice_on = "computer"
                await self._play_mac(first)
        finally:
            _voice_on = None
            barge_in_controller.clear_playback(playback_token)
            if self.text:
                eyes.last_said = self.text   # before the live track goes, so the page never flicks back
                computer.controller.said(self.text)   # a shortcut's "Run X?" only counts if X was said
            speech_now = None
            if body is not None:
                body.quiet()
            if ears is not None:
                ears.muted.clear()
        self.tl.mark("done")
        return not self.cancel.is_set()

    def _abort(self) -> None:
        self.cancel.set()
        if brain is not None:
            brain.abandon()
        self.sentences.put(None)  # wake the voice thread so it can exit
        self.audio.put(None)

    def abort_playback(self) -> None:
        """Stop active playback immediately on barge-in (flushes queues & unblocks waits)."""
        self._abort()
        robot_speak_done.set()
        web_speak_done.set()

    async def _play_robot(self, first: bytes) -> None:
        """Stream PCM to the robot (docs/protocol.md) and wait until it has played or is aborted."""
        robot_speak_done.clear()
        # bytes 0 = length unknown: the robot starts after 200 ms of buffer.
        await send_to_robot({"type": "speak_begin", "bytes": 0})
        self.tl.mark("speaking")
        self.track.play_from(0, time.time() + self.ROBOT_START_LAG, 0)
        buf = bytearray()
        total = 0
        started = time.monotonic()
        chunk: bytes | None = first
        while chunk is not None and not self.cancel.is_set():
            buf += chunk
            while len(buf) >= FRAME_BYTES:
                if self.cancel.is_set():
                    return
                ahead = total / SpeechTrack.RATE - (time.monotonic() - started)
                if ahead > ROBOT_AUDIO_AHEAD_S:
                    await asyncio.sleep(min(0.05, ahead - ROBOT_AUDIO_AHEAD_S))
                    continue
                if robot_socket is None:
                    return
                await robot_socket.send(b"\x01" + bytes(buf[:FRAME_BYTES]))
                del buf[:FRAME_BYTES]
                total += FRAME_BYTES
                self.track.gave(total)
            chunk = await self._next()
        if self.cancel.is_set():
            return
        if buf and robot_socket is not None:
            await robot_socket.send(b"\x01" + bytes(buf))
            total += len(buf)
            self.track.gave(total)
        await send_to_robot({"type": "speak_end"})
        try:
            await asyncio.wait_for(robot_speak_done.wait(), timeout=total / 32000 + 5)
        except asyncio.TimeoutError:
            print("(robot never said it finished speaking)")

    async def _play_screen(self, first: bytes, screen) -> None:
        """Stream the reply to a screen with a speaker (the mirror: web/app.js plays it with WebAudio), the same
        16 kHz PCM frames and pacing as the robot, and wait until it says it has played it or is cut off."""
        web_speak_done.clear()
        ws = screen.websocket
        room = screen.room_id
        await screen.send_json(make_envelope("speak_begin", room, {"rate": SpeechTrack.RATE // 2}))
        self.tl.mark("speaking")
        self.track.play_from(0, time.time() + self.ROBOT_START_LAG, 0)
        buf = bytearray()
        total = 0
        started = time.monotonic()
        chunk: bytes | None = first
        try:
            while chunk is not None and not self.cancel.is_set():
                if chunk != self.BREAK:
                    buf += chunk
                while len(buf) >= FRAME_BYTES:
                    if self.cancel.is_set():
                        return
                    ahead = total / SpeechTrack.RATE - (time.monotonic() - started)
                    if ahead > ROBOT_AUDIO_AHEAD_S:
                        await asyncio.sleep(min(0.05, ahead - ROBOT_AUDIO_AHEAD_S))
                        continue
                    await ws.send(b"\x01" + bytes(buf[:FRAME_BYTES]))
                    del buf[:FRAME_BYTES]
                    total += FRAME_BYTES
                    self.track.gave(total)
                chunk = await self._next()
            if self.cancel.is_set():
                return
            if buf:
                await ws.send(b"\x01" + bytes(buf))
                total += len(buf)
                self.track.gave(total)
            await screen.send_json(make_envelope("speak_end", room, {}))
            try:
                await asyncio.wait_for(web_speak_done.wait(), timeout=total / SpeechTrack.RATE + 5)
            except asyncio.TimeoutError:
                print(f"({screen.device_type} in the {room} never said it finished speaking)")
        except websockets.ConnectionClosed:
            print(f"({screen.device_type} in the {room} went away mid-reply)")
        finally:
            if self.cancel.is_set():
                await screen.send_json(make_envelope("abort_audio", room, {}))

    async def _play_mac(self, first: bytes) -> None:
        """No robot, or the voice set to the computer: play each sentence on the Mac as soon as it's complete."""
        self.tl.mark("speaking")
        buf = bytearray()
        played = 0
        chunk: bytes | None = first
        try:
            while chunk is not None and not self.cancel.is_set():
                if chunk == self.BREAK:
                    if buf:
                        await self._play_mac_line(bytes(buf), played)
                        played += len(buf)
                        buf = bytearray()
                else:
                    buf += chunk
                chunk = await self._next()
            if buf and not self.cancel.is_set():
                await self._play_mac_line(bytes(buf), played)
        finally:
            await self._send_mouth(-1)   # done talking: mouth shut

    async def _play_mac_line(self, pcm: bytes, at_byte: int) -> None:
        """Play one sentence on the Mac while the robot's mouth moves along. The robot only moves its mouth by
        itself for audio its own speaker plays, so here we send it the loudness, in step with the playback."""
        self.track.play_from(at_byte, time.time() + self.MAC_PLAY_LAG, at_byte + len(pcm))
        moving = asyncio.ensure_future(self._mouth_along(pcm))
        try:
            await self.loop.run_in_executor(None, mouth.play, pcm, self.cancel)
        finally:
            moving.cancel()

    MOUTH_STEP = 0.04      # s per loudness message (25 a second)
    MAC_PLAY_LAG = 0.08    # s before afplay is audible
    ROBOT_START_LAG = 0.2  # s: the robot starts playing once it holds 200 ms of audio

    async def _mouth_along(self, pcm: bytes) -> None:
        import numpy as np
        a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        n = int(mouth.SAMPLE_RATE * self.MOUTH_STEP)
        t0 = self.loop.time() + self.MAC_PLAY_LAG
        for k, i in enumerate(range(0, len(a), n)):
            level = float(np.sqrt(np.mean(a[i:i + n] ** 2)))   # same measure as the robot's speaker.level()
            wait = t0 + k * self.MOUTH_STEP - self.loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            await self._send_mouth(level)

    @staticmethod
    async def _send_mouth(level: float) -> None:
        rounded = round(level, 3)
        if robot_socket is not None:
            try:
                await robot_socket.send(json.dumps({"type": "mouth", "level": rounded}))
            except Exception:
                pass   # the robot dropped off; speech carries on
        if hub_registry.all_clients():
            room = hub_registry.active_room or config.DEFAULT_ROOM_ID
            await hub_registry.broadcast(
                make_envelope("mouth", room, {"level": rounded}),
                device_types={"magic_mirror", "dashboard"},
            )


# ── Seeing ───────────────────────────────────────────────────────────────────

async def request_snapshot(force: bool = False) -> None:
    """Ask the robot for one sharp still (SNAPSHOT_SIZE). One request in flight at a time unless forced."""
    global snapshot_asked_at
    if robot_socket is None or not config.SNAPSHOT_SIZE or not config.SEND_CAMERA_TO_BRAIN:
        return
    if not force and time.time() - snapshot_asked_at < 1.0:
        return
    snapshot_asked_at = time.time()
    snapshot_arrived.clear()
    await send_to_robot({"type": "snapshot", "size": config.SNAPSHOT_SIZE})


def on_snapshot(jpeg: bytes) -> None:
    global snapshot
    snapshot = (rotate_jpeg(jpeg, config.CAMERA_ROTATE, config.CAMERA_MIRROR), time.time())
    snapshot_arrived.set()


async def best_picture(since: float | None = None, wait: float = 1.0) -> bytes | None:
    """The sharpest picture taken after `since` (default: the last 4 s): a snapshot, waiting up to `wait` for one
    that's on its way (asking for one if none is), else the newest stream frame."""
    since = time.time() - 4.0 if since is None else since
    if config.SNAPSHOT_SIZE and robot_socket is not None:
        if snapshot[1] < since:
            if snapshot_asked_at < since:
                await request_snapshot(force=True)
            end = time.time() + wait
            while snapshot[1] < since and time.time() < end:
                try:
                    await asyncio.wait_for(snapshot_arrived.wait(), max(0.01, end - time.time()))
                except asyncio.TimeoutError:
                    break
                snapshot_arrived.clear()
        if snapshot[1] >= since:
            return snapshot[0]
    return eyes.latest()


_listening_trick = False


def speech_began() -> None:
    """You started talking (the ears' callback, on the event loop): show the equalizer bars while awake."""
    global _listening_trick
    speech_started.set()
    if (time.time() < awake_until and not speaking_now() and not focus.active
            and (dancer is None or not dancer.dancing)):
        _listening_trick = True
        asyncio.ensure_future(play_trick("listen", ms=4000))


def turn_ended() -> None:
    """You stopped talking (the ears' callback, on the event loop): end the equalizer, fire an immediate <100 ms
    reflex frame, AND take a sharp still now while your words are turned into text."""
    global _listening_trick
    if _listening_trick:
        _listening_trick = False
        asyncio.ensure_future(play_trick("stop"))
    asyncio.ensure_future(reflex_dispatcher.dispatch_vad_end(hub_registry.active_room, v=choose_look("thinking")))
    asyncio.ensure_future(request_snapshot(force=True))


def speaking_now() -> bool:
    """His voice is playing (the ears are muted for it)."""
    return ears is not None and ears.muted.is_set()


async def gesture_seen(name: str) -> None:
    """A wave from perception, while he's asleep, wakes him (the only gesture that does anything)."""
    global awake_until
    if (not config.GESTURE_REACTIONS or name != "wave" or robot_socket is None or thinking or speaking_now()
            or focus.active):   # a focus session: he only speaks up about the phone
        return
    if time.time() < awake_until:
        return   # awake already: nothing to do
    print(f"(saw a wave — {config.ROBOT_NAME} wakes up)")
    feel("wave")
    awake_until = time.time() + config.AWAKE_SECONDS
    await wake_up()
    await send_to_robot({"type": "emotion", "name": "surprised"})
    await say(personality.LINES["wake"])
    awake_until = time.time() + config.AWAKE_SECONDS


async def converse(question: str, ended_at: float | None = None, heard_at: float | None = None,
                   interruptible: bool = True) -> bool:
    """Ask the brain, show the face, and speak the answer as it forms.
    Returns False if the human started talking again before Rocky spoke
    (the reply was dropped and the question is still open). Not
    interruptible: focus mode's lines, which talk nearby doesn't cancel."""
    global awake_until
    computer.controller.new_turn(question)
    loop = asyncio.get_running_loop()
    tl = Timeline(ended_at or time.time())
    if heard_at is not None:
        tl.marks["heard"] = heard_at
    speech_started.clear()
    if not game.playing:
        await clear_drawing()   # a new question: his face back from the last drawing (not mid-game: you're guessing)
    await send_to_robot({"type": "emotion", "name": "thinking"})
    camera_wanted = config.SEND_CAMERA_TO_BRAIN and wants_camera(question)
    passive = False
    if camera_wanted:
        jpeg = await best_picture(since=ended_at)   # the still taken as you stopped talking
    elif config.SEND_CAMERA_TO_BRAIN and config.VISION_EVERY_QUESTION:
        jpeg = eyes.latest()   # for context only: the live stream frame, no waiting, and lighter for the model
        passive = jpeg is not None
    else:
        jpeg = None
    if jpeg is not None:
        tl.mark("picture")
    if camera_wanted and jpeg is None:
        print("  (camera has no fresh frame — telling him he can't see right now)")
    # The face detector's note, only next to a picture (a question about seeing, or one along for context): with
    # other questions it only invited him to talk about how you look in answers that had nothing to do with it.
    notes = perception.describe() \
        if perception is not None and config.PERCEPTION and (camera_wanted or jpeg is not None) else ""
    if notes:
        print("  " + notes)
    reply = SpokenReply(loop, tl)
    reply.think_and_speak(question, jpeg, camera_wanted, notes, passive)
    if body is not None:
        body.ponder()   # after the picture: a glance up while he thinks
    working = asyncio.ensure_future(_working_eyes(reply, looking=camera_wanted and jpeg is not None))
    global thinking
    thinking = True
    try:
        finished = await reply.play(interruptible)
    except Exception as e:  # a speaker hiccup shouldn't kill the server
        print(f"(could not speak: {e})")
        finished = True
    finally:
        thinking = False
        reply.started = True
        with contextlib.suppress(Exception):
            await working
        if body is not None:
            body.quiet()
    if not finished:
        print("  (you kept talking — Rocky will hear the rest and answer once)")
        await send_to_robot({"type": "emotion", "name": "neutral"})
        return False
    if reply.text:
        eyes.last_said = reply.text
        if config.DEBUG_TTS_CHECK and reply.pcm:
            loop.run_in_executor(None, check_tts, reply.text, b"".join(reply.pcm))
    awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)   # a drawing may keep him up longer
    tl.report()
    return True


async def _working_eyes(reply: "SpokenReply", looking: bool) -> None:
    """His eyes while he works on a reply: a visor scanning across while he looks at a picture, or, if the answer
    is slow to come, a spinner made of his two eyes. Both end (they morph back) as his voice starts. If neither
    showed, now and then his eyes react as he starts talking, with a trick for his emotion."""
    if not config.EYE_TRICKS:
        return
    shown = False
    if not looking:
        for _ in range(int(config.TRICK_THINKING_AFTER_S / 0.05)):
            if reply.started:
                break
            await asyncio.sleep(0.05)
    if not reply.started:
        shown = await send_to_robot(eye_tricks.message("scan" if looking else "loading", ms=-1))
    while not reply.started:
        await asyncio.sleep(0.05)
    if shown:
        await send_to_robot(eye_tricks.message("stop"))
    elif reply.spoken and not reply.cancel.is_set():
        await _react(reply.emotion, reply.tagged)


_last_reaction = -1e9   # time.monotonic() of his last reaction


async def _react(emotion: str, tagged: bool = False) -> bool:
    """Now and then (REACTION_CHANCE, at most every REACTION_GAP_S) a trick for his emotion: eye_tricks.REACTIONS.
    Not when the reply asks for a trick of its own."""
    global _last_reaction
    now = time.monotonic()
    chance = config.REACTION_CHANCE * (0.4 + mood.now().energy)   # livelier when he has energy
    if tagged or now - _last_reaction < config.REACTION_GAP_S or random.random() >= chance:
        return False
    msg = eye_tricks.reaction(emotion)
    if msg is None:
        return False
    _last_reaction = now
    return await send_to_robot(msg)


def feel(event: str) -> None:
    """Something happened that moves his mood (memory/mood.py, EVENTS): nudge it, keep it, show it. From any thread."""
    try:
        on_loop = asyncio.get_running_loop() is main_loop
    except RuntimeError:
        on_loop = False
    if not on_loop:
        if main_loop is not None:
            main_loop.call_soon_threadsafe(feel, event)
        return
    if not mood.feel(event):
        return
    with contextlib.suppress(Exception):
        memory_store.save_mood(mood.vector)
    if body is not None:
        body.energy = mood.vector.energy


async def play_trick(name: str, arg=None, ms: int = 0) -> bool:
    """An eye trick on the robot and the web faces (brain/eye_tricks.py)."""
    if not config.EYE_TRICKS:
        return False
    return await send_to_robot(eye_tricks.message(name, arg, ms))


def _clock_text(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


async def say(text: str) -> bytes:
    """Speak a fixed line: through the robot's speaker when it's connected,
    else the Mac. Ears are muted meanwhile so Rocky doesn't hear himself."""
    reply = SpokenReply(asyncio.get_running_loop(), Timeline(time.time()))
    reply.speak_fixed(text)
    try:
        await reply.play(interruptible=False)
    except Exception as e:
        print(f"(could not speak: {e})")
    return b"".join(reply.pcm)


_tts_checker = None


def check_tts(text: str, pcm: bytes) -> None:
    """Transcribe what the voice model produced and compare it with the text
    it was given. Extra words = the model hallucinated (a laugh, "hello", a
    sound). Runs in a worker thread; prints only when something's off."""
    global _tts_checker
    from .ears import Transcriber
    if _tts_checker is None:
        _tts_checker = Transcriber("base.en")
    import numpy as np
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    heard_text = _tts_checker.transcribe(audio)
    words = lambda t: set(re.findall(r"[a-z']+", t.lower()))
    said, got = words(mouth.clean_for_tts(text)), words(heard_text)
    extra = got - said
    missing = said - got
    # Transcription is imperfect: only shout when several words are foreign.
    if len(extra) >= 3 or (len(extra) >= 2 and len(extra) >= len(got) / 3):
        print(f"  !! TTS CHECK: audio contains words not in the text: {sorted(extra)}")
        print(f"     text : {text}\n     heard: {heard_text}")
    elif len(missing) >= max(3, len(said) // 2):
        print(f"  !! TTS CHECK: audio is missing much of the text. heard: {heard_text}")


async def set_volume(level: float) -> None:
    global speaker_volume
    speaker_volume = max(0.0, min(1.0, level))
    await send_to_robot({"type": "volume", "level": speaker_volume})
    persist("rocky", "volume", speaker_volume)


# ── The live-view console (the brain's own page on :8767; the launcher's on :8766) 

def console_state() -> dict:
    """Extra fields for /status: everything the page shows beyond the camera."""
    now = time.time()
    return {
        "robot": robot_socket is not None,
        "listening": ears is not None,
        "mic": ears.source if ears is not None else None,
        "mic_device": ears.device_name if ears is not None and ears.has_mac_mic else None,
        "mic_missing": ears.device_missing if ears is not None else None,
        "level": ears.level if ears is not None else 0.0,
        "speech_prob": ears.speech_prob if ears is not None else 0.0,
        "hearing": ears.hearing if ears is not None else False,
        # the dashboard strip's bar: the whole last quarter second, not just its newest 32 ms
        **dict(zip(("level_recent", "speech_recent", "voice_recent"), ears.recent() if ears is not None else (0.0, 0.0, False))),
        "speaking": ears.muted.is_set() if ears is not None else False,
        "thinking": thinking,
        "awake": now < awake_until,
        "awake_for": max(0.0, awake_until - now),
        "emotion": current_emotion,
        "variant": current_variant,
        "emotions": config.EMOTIONS,
        "mood": mood.snapshot(),
        "notices": perception.summary() if perception is not None and config.PERCEPTION else None,
        "voice": {k: getattr(config, k) for k in VOICE_TUNABLE},
        "head_held": head_held,
        "tracking_enabled": tracker.enabled if tracker is not None else False,
        "volume": speaker_volume,
        "speaker_out": speaker_out,
        "camera_rotate": config.CAMERA_ROTATE,
        "limits": {"pan": config.TRACK_PAN_LIMIT, "tilt": [config.TRACK_TILT_MIN, config.TRACK_TILT_MAX]},
        "tuning": {k: getattr(config, k) for k in TUNABLE},
        "speech": speech_now.snapshot() if speech_now is not None else None,   # his words as he says them
        "computer": computer.controller.status(),
        "focus": focus.status(),
        "active_room": hub_registry.active_room,
        "hub": hub_registry.status_snapshot(),
    }


def console_command(action: str, payload: dict) -> dict:
    """A control from the page. Runs on the HTTP thread; hops onto the event
    loop. Raises ValueError for anything the page shouldn't have asked."""
    fut = asyncio.run_coroutine_threadsafe(_console_command(action, payload), main_loop)
    return fut.result(timeout=10)


def _number(payload: dict, key: str, lo: float, hi: float) -> float:
    try:
        v = float(payload[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{key} must be a number")
    if not (lo <= v <= hi):
        raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
    return v


async def _console_command(action: str, payload: dict) -> dict:
    global awake_until, speaker_out
    if action == "emotion":
        name = payload.get("name")
        if name not in config.EMOTIONS:
            raise ValueError(f"emotions: {', '.join(config.EMOTIONS)}")
        await send_to_robot({"type": "emotion", "name": name})
    elif action == "face_preview":
        # The dashboard's face editor: show an unsaved pack on the robot (not kept in its flash), awake, with this
        # emotion. face_restore puts the chosen pack back.
        pack = faces.clean(payload.get("pack"))
        name = payload.get("emotion") or "neutral"
        if name not in config.EMOTIONS:
            raise ValueError(f"emotions: {', '.join(config.EMOTIONS)}")
        look = int(payload.get("variant") or 0)
        if not 0 <= look < faces.look_count(pack, name):
            raise ValueError(f"{name} has {faces.look_count(pack, name)} looks")
        if robot_socket is None:
            raise ValueError("the robot isn't connected")
        if time.time() >= awake_until:
            awake_until = time.time() + config.AWAKE_SECONDS
            await wake_up()
        await send_to_robot(faces.robot_message(pack, save=False))
        await send_to_robot({"type": "emotion", "name": name, "v": look})
    elif action == "face_restore":
        await send_face_pack()
    elif action == "trick":
        # The dashboard's trick buttons: {"name": "spell", "arg": "HI"}; name "stop" ends one.
        msg = eye_tricks.message(str(payload.get("name") or ""), payload.get("arg"), int(payload.get("ms") or 0))
        if time.time() >= awake_until and msg["name"] != "stop":
            awake_until = time.time() + config.AWAKE_SECONDS
            await wake_up()
        await send_to_robot(msg)
    elif action == "head":
        pan = _number(payload, "pan", -config.TRACK_PAN_LIMIT, config.TRACK_PAN_LIMIT)
        tilt = _number(payload, "tilt", config.TRACK_TILT_MIN, config.TRACK_TILT_MAX)
        if body is not None:
            body.stop()
        if tracker is not None and tracker.enabled:
            await set_tracking(False)
        await set_head_held(True)
        await send_to_robot({"type": "pan", "deg": pan})
        await send_to_robot({"type": "tilt", "deg": tilt})
        if tracker is not None:
            tracker.note_pose(pan=pan, tilt=tilt)
        if watcher.active:
            watch_here(pan, tilt)
    elif action == "center":
        if body is not None:
            body.stop()
        if tracker is not None and tracker.enabled:
            await set_tracking(False)
        await set_head_held(False)
        await send_to_robot({"type": "pan", "deg": 0})
        await send_to_robot({"type": "tilt", "deg": 0})
        if tracker is not None:
            tracker.note_pose(pan=0, tilt=0)
    elif action == "gesture":
        # Try one emotion's body language: his face shows it and the head plays its gesture and a few seconds of
        # sway (wakes him if he's asleep; nothing moves while tracking is on).
        name = payload.get("name")
        if name not in config.EMOTIONS:
            raise ValueError(f"emotions: {', '.join(config.EMOTIONS)}")
        if time.time() >= awake_until:
            await wake_up()
        awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
        await send_to_robot({"type": "emotion", "name": name})
        if body is not None:
            body.test(name)
    elif action == "dance":
        # the dashboard's Dance button (a routine at random, or {"name": ...}); wakes him if he's asleep
        if time.time() >= awake_until:
            await wake_up()
            await send_to_robot({"type": "emotion", "name": "happy"})
        awake_until = max(awake_until, time.time() + config.AWAKE_SECONDS)
        name = payload.get("name")
        picked = start_dance(name if isinstance(name, str) else None)
        if picked is None:
            raise ValueError("the robot isn't connected")
        return {"dance": picked}
    elif action == "volume":
        await set_volume(_number(payload, "level", 0.0, 1.0))
    elif action == "speaker_out":
        out = payload.get("out")
        if out not in ("robot", "computer"):
            raise ValueError("out must be robot or computer")
        speaker_out = out
        persist("rocky", "speaker_out", out)
        print(f"console: voice plays on the {out}")
    elif action == "camera_rotate":
        deg = int(_number(payload, "deg", 0, 270))
        if deg not in (0, 90, 180, 270):
            raise ValueError("deg must be 0, 90, 180 or 270")
        config.CAMERA_ROTATE = deg
        persist("rocky", "camera_rotate", deg)
        print(f"console: camera turned {deg} deg clockwise")
    elif action == "track":
        on = bool(payload.get("on", True))
        if on and time.time() >= awake_until:
            awake_until = time.time() + config.AWAKE_SECONDS
            await wake_up()
            await send_to_robot({"type": "emotion", "name": "neutral"})
        await set_tracking(on)
    elif action == "sleep":
        if payload.get("on", True):
            awake_until = 0.0
            await send_to_robot({"type": "emotion", "name": "sleepy"})
            await fall_asleep()
        else:
            awake_until = time.time() + config.AWAKE_SECONDS
            await wake_up()
            await send_to_robot({"type": "emotion", "name": "neutral"})
    elif action in ("say", "ask"):
        text = str(payload.get("text", "")).strip()
        if not text or len(text) > 300:
            raise ValueError("text must be 1 to 300 characters")
        print(f"console: {action} {text}")
        asyncio.create_task(say(text) if action == "say" else converse(text))
    elif action == "tune":
        key = payload.get("key")
        if key not in TUNABLE:
            raise ValueError(f"tunable: {', '.join(TUNABLE)}")
        value = _number(payload, "value", *TUNABLE[key])
        setattr(config, key, value)
        if ears is not None:
            ears.apply_config()
        if key == "AWAKE_SECONDS":
            persist("rocky", "awake_seconds", value)
        else:
            persist(_TUNE_SECTION[key], key, value)
        print(f"console: {key} = {value:g} (saved)")
    elif action == "voice":
        # Speaker tuning; takes effect on the next reply.
        key = payload.get("key")
        if key not in VOICE_TUNABLE:
            raise ValueError(f"voice settings: {', '.join(VOICE_TUNABLE)}")
        value = _number(payload, "value", *VOICE_TUNABLE[key])
        setattr(config, key, value)
        persist("voice", key, value)
        print(f"console: {key} = {value:g} (saved)")
    elif action == "focus":
        # the dashboard's Focus card: {"on": true, "minutes": 25} starts a session, {"on": false} ends it
        if payload.get("on", True):
            if not decisions.available():
                raise ValueError("focus mode needs OPENAI_API_KEY in server/.env (then restart the server)")
            if robot_socket is None:
                raise ValueError("the robot isn't connected: focus mode watches through its camera")
            await start_focus(_number(payload, "minutes", 1, 180), announce=True)
        elif focus.active:
            note = focus.note("stopped")
            focus.stop()
            asyncio.create_task(converse(note, interruptible=False))
    elif action == "settings_reload":
        await reload_settings()
    else:
        raise ValueError(f"no such control: {action}")
    return {}


# ── Listening ────────────────────────────────────────────────────────────────

async def mic_meter() -> None:
    """Three seconds of live mic level and speech probability, so you can see
    whether it hears you."""
    if ears is None:
        print("(not listening — type `listen` first)")
        return
    which = "robot mic" if ears.source == "robot" else f"Mac mic \"{ears.device_name}\""
    print(f"{which}: talk for 3 seconds...")
    peak_level = 0.0
    peak_prob = 0.0
    for _ in range(12):
        await asyncio.sleep(0.25)
        level, prob = ears.level, ears.speech_prob
        peak_level = max(peak_level, level)
        peak_prob = max(peak_prob, prob)
        print(f"  level {level:.3f} {'#' * min(40, int(level * 500)):40s} speech {prob:.2f}")
    print(f"peak level {peak_level:.3f}, peak speech probability {peak_prob:.2f} (needs > {config.VAD_THRESHOLD}) ->",
          "speech detected" if peak_prob > config.VAD_THRESHOLD else
          ("NOT DETECTED: raise MIC_GAIN in firmware config.h, or get closer" if ears.source == "robot" else
           "NOT DETECTED: wrong mic, gain down, or no mic permission"))
    if ears.source == "mac":
        import sounddevice as sd
        print("other inputs:", ", ".join(f"[{i}] {d['name']}" for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0))


def _screen_hears(websocket, client, pcm: bytes) -> None:
    """A frame from a screen's microphone (the mirror's page): to that screen's own ears, made on its first frame.
    Until the main ears are up there's no speech model to share, so those frames are dropped."""
    got = screen_ears.get(websocket)
    if isinstance(got, ScreenEars):
        got.push_audio(pcm)
        return
    if got is not None or ears is None:
        return   # still loading, or it failed once (said so): drop the frame
    screen_ears[websocket] = "loading"
    loop = asyncio.get_running_loop()
    name = f"{client.device_type}[{client.room_id}]"

    def heard_there(text: str, t0: float, t1: float, voice=None) -> None:   # on the event loop
        now = hub_registry.get_by_ws(websocket)   # its room as it is now (a page can move rooms)
        if now is not None:
            heard.put_nowait((text, t0, t1, time.time(), (now.room_id, now.device_type), voice))

    def make() -> ScreenEars:
        return ScreenEars(name, ears.transcriber, ears.muted,
                          on_utterance=lambda text, t0, t1, *v: loop.call_soon_threadsafe(heard_there, text, t0, t1, *v),
                          on_speech_start=lambda: loop.call_soon_threadsafe(speech_began),
                          voiceprint=voice_model.embed if voice_model is not None else None)

    def ready(fut: asyncio.Future) -> None:
        try:
            new = fut.result()
        except Exception as e:
            print(f"(couldn't listen through the {name}: {e})")
            if websocket in screen_ears:
                screen_ears[websocket] = "failed"
            return
        if screen_ears.get(websocket) == "loading":
            screen_ears[websocket] = new
            print(f"listening through the {name} too")
        else:
            new.stop()   # it went away while loading

    loop.run_in_executor(None, make).add_done_callback(ready)


async def start_listening() -> None:
    global ears
    loop = asyncio.get_running_loop()
    print(f"loading speech model {config.STT_MODEL} and the turn-taking models (first run downloads them)...")
    try:
        ears = await loop.run_in_executor(
            None,
            lambda: Ears(
                on_utterance=lambda text, t0, t1, *v: loop.call_soon_threadsafe(
                    heard.put_nowait, (text, t0, t1, time.time(), None, *v)
                ),
                on_speech_start=lambda: loop.call_soon_threadsafe(speech_began),
                on_turn_end=lambda: loop.call_soon_threadsafe(turn_ended),
                device=config.MIC_DEVICE,
            ),
        )
        mic = await loop.run_in_executor(None, ears.start)
    except Exception as e:
        ears = None
        print(f"(could not start listening: {e})")
        print("  check: mic plugged in? Is your terminal allowed to use the microphone (macOS:")
        print("  System Settings > Privacy & Security > Microphone)? MIC_DEVICE in server/.env?")
        return
    if ears.mac_error:
        print(f"(Mac mic unavailable: {ears.mac_error})")
        print("  the robot's mic still works; for a Mac fallback check MIC_DEVICE in server/.env,")
        print("  plug the interface in, or allow the Terminal to use the microphone")
    else:
        print(f"listening on \"{mic}\" — say \"hey {config.ROBOT_NAME}\"")
    if ears.device_missing:
        print(f"(\"{ears.device_missing}\" isn't plugged in: listening on the default input until it is)")
    pick_mic_source()
    await update_robot_mic()
    if config.VOICE_ID:
        asyncio.create_task(_load_voice_model())


async def _load_voice_model() -> None:
    """Voices: loaded after listening starts (the first time it downloads ~26 MB), so it doesn't hold him up."""
    global voice_model
    if voice_model is None:
        try:
            voice_model = await asyncio.to_thread(VoiceModel)
        except Exception as e:
            print(f"(voice recognition off: {e})")
            return
    if ears is not None:
        ears.voiceprint = voice_model.embed
    for e in screen_ears.values():
        if isinstance(e, ScreenEars):
            e.voiceprint = voice_model.embed
    known = people_book.names("voice")
    print("voice recognition: on — " + (f"knows {', '.join(known)}" if known else
                                        f"say \"{config.ROBOT_NAME}, my name is ...\" to be known"))


_face_learned: dict[str, float] = {}   # name → when a face print was last added (at most one every 30 s)
_voice_known: tuple[str, float] = ("", 0.0)   # the last person known by voice on the robot's own mic, and when


def _note_faces(found: list, now: float) -> list[str]:
    """Faces the camera sees: who they are, and, when one face is in view just as someone he knows by voice is
    talking to the robot, that face is theirs. Returns the names seen."""
    names = []
    for _box, vec in found:
        m = people_book.match("face", vec)
        if m.name is not None:
            names.append(m.name)
            faces_seen[m.name] = now
            if m.learn and now - _face_learned.get(m.name, 0) > 30:
                people_book.add(m.name, "face", vec)
                _face_learned[m.name] = now
    who, at = _voice_known
    if len(found) == 1 and who and now - at < 8 and now - _face_learned.get(who, 0) > 30:
        m = people_book.match("face", found[0][1])
        if m.name in (None, who):   # nobody else's face
            people_book.add(who, "face", found[0][1])
            _face_learned[who] = now
            faces_seen[who] = now
            if who not in names:
                names.append(who)
                print(f"  (learned a look at {who}'s face)")
    return names


async def faces_loop() -> None:
    """Every few seconds, who's in front of the robot's camera (brain/people.py)."""
    global face_model
    if not config.FACE_ID:
        return
    while True:
        await asyncio.sleep(3)
        jpeg = eyes.latest()
        if jpeg is None or hub_registry.active_robot() is None:
            continue
        if face_model is None:
            try:
                face_model = await asyncio.to_thread(FaceModel)
            except Exception as e:
                print(f"(face recognition off: {e})")
                return
            print("face recognition: on")
        try:
            found = await asyncio.to_thread(face_model.embed, jpeg)
            await asyncio.to_thread(_note_faces, found, time.time())
        except Exception as e:
            print(f"  (face check failed: {e})")


def stop_listening() -> None:
    global ears
    if ears is not None:
        ears.stop()
        ears = None
    print("stopped listening")


async def head_loop() -> None:
    """Sends the tracker's head moves to the robot, and says when a face is found or lost."""
    was_tracking = False
    while True:
        pan, tilt, tracking = await head_moves.get()
        if tracker is not None and not tracker.enabled:
            continue
        if tracking != was_tracking:
            print("tracking: face found — head follows" if tracking else "tracking: face lost — head stays put")
            was_tracking = tracking
        if pan is not None:
            await send_to_robot({"type": "pan", "deg": pan})
        if tilt is not None:
            await send_to_robot({"type": "tilt", "deg": tilt})
        eyes.tracking_info["tracking"] = tracking


async def doze_loop() -> None:
    """When the awake clock runs out, he nods off on his own (sleepy face,
    no announcement). Saying "hey Rocky" wakes him again. Not during a focus
    session: his face stays up until it ends."""
    was_awake = False
    while True:
        await asyncio.sleep(1)
        awake = time.time() < awake_until or focus.active or watcher.active   # dozing would center the head
        if was_awake and not awake:
            print(f"({config.ROBOT_NAME} dozed off — say \"hey {config.ROBOT_NAME}\" to wake him)")
            await fall_asleep()
        was_awake = awake


async def _next_heard() -> tuple | None:
    """Wait for the rest of an interrupted question. Keeps waiting while the
    ears still hear speech; gives up after a few quiet seconds."""
    waited = 0.0
    while True:
        try:
            return await asyncio.wait_for(heard.get(), timeout=0.5)
        except asyncio.TimeoutError:
            waited += 0.5
            hearing = ears is not None and ears.hearing
            if (not hearing and waited >= 4.0) or waited >= 30.0:
                return None


async def voice_loop() -> None:
    """Turns what the ears hear into conversations. A bug in one turn must
    not kill the loop (then nothing you say would get through), so each turn
    is guarded."""
    global _turn_source, _turn_voice
    while True:
        item = await heard.get()
        source = item[4] if len(item) > 4 else None
        if _echo_of_last(item[0], source, item[3]):
            print(f"(heard that in two rooms; once is enough: {item[0]})")
            continue
        async with _get_turn_lock():
            _turn_source = source   # where it was asked: the answer goes there
            _turn_voice = item[5] if len(item) > 5 else None   # who asked, if the clip was long enough to tell
            try:
                await _handle_heard(item[:4])
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"(voice loop error, ignoring that turn: {e})")
            finally:
                _turn_source = None
                _turn_voice = None


_last_heard_line: tuple[str, tuple | None, float] = ("", None, 0.0)


def _echo_of_last(text: str, source: tuple | None, at: float) -> bool:
    """The same words from a different mic within a few seconds: the robot and a mirror both heard you."""
    global _last_heard_line
    said = normalize(text)
    last, last_source, last_at = _last_heard_line
    _last_heard_line = (said, source, at)
    return bool(said) and said == last and source != last_source and at - last_at < 3.0


async def _handle_heard(item: tuple[str, float, float, float]) -> None:
    global awake_until
    text, started_at, ended_at, heard_at = item
    woke, question = strip_wake_word(text)
    if focus.active:
        # A focus session: he answers nothing (talk to people, or to yourself), only "hey Rocky, stop focus".
        if woke and any(p in normalize(question) for p in config.FOCUS_STOP_PHRASES):
            print(f"{config.HUMAN_NAME}: {text}")
            note = focus.note("stopped")
            focus.stop()
            await converse(note, interruptible=False)
        else:
            print(f"(focus mode, not answering: {text})")
        return
    # Judge the follow-up window by when you STARTED talking, not by when
    # the transcript arrived — long sentences shouldn't time out.
    if not woke and started_at >= awake_until:
        print(f"(heard, ignoring: {text})")
        return
    _human_spoke()
    print(f"{_speaker_label()}: {text}")
    eyes.last_heard = text
    if woke and started_at >= awake_until:
        feel("woken")
    for event in events_in_words(question):
        feel(event)
    watcher.heard()   # your answer to "the water is boiling!": no more reminders
    awake_until = time.time() + config.AWAKE_SECONDS  # anything you say keeps him up
    norm = normalize(text)
    lines = personality.LINES
    if (watcher.active or watcher.reminding) and any(p in norm for p in config.WATCH_STOP_PHRASES) \
            and not any(p in norm for p in config.TRACK_ON_PHRASES):
        # "stop watching" is face tracking's too (TRACK_OFF_PHRASES): while he watches something, it means that.
        if woke:
            await wake_up()
        event = watcher.event
        watcher.stop()
        await converse(f"({config.HUMAN_NAME} asked you to stop watching for {event}, so you have stopped. Say so in "
                       "one short line, in character. Use no abilities.)", interruptible=False)
        return
    if any(p in norm for p in config.TRACK_ON_PHRASES) and not any(p in norm for p in config.TRACK_OFF_PHRASES):
        if woke:
            await wake_up()
        await set_tracking(True)
        print(f"{config.ROBOT_NAME} [happy]: {lines['track_on']}")
        await send_to_robot({"type": "emotion", "name": "happy"})
        await say(lines["track_on"])
        return
    if any(p in norm for p in config.TRACK_OFF_PHRASES):
        await set_tracking(False)
        print(f"{config.ROBOT_NAME} [neutral]: {lines['track_off']}")
        await send_to_robot({"type": "emotion", "name": "neutral"})
        await say(lines["track_off"])
        return
    if any(p in norm for p in config.SLEEP_PHRASES) and \
            routines.match(question or text, routines.load(), config.ROBOT_NAME.lower()) is not None:
        # "Good night" is a routine too (lights off, lock up, tomorrow's first thing), and he sleeps after it.
        if await _quick_answer(question or text, hub_registry.active_room or config.DEFAULT_ROOM_ID):
            return
    if any(p in norm for p in config.SLEEP_PHRASES):
        # "Rocky, sleep": goodnight line, sleepy face, and only "hey Rocky"
        # wakes him. No brain call.
        awake_until = 0.0
        global _sent_to_sleep
        _sent_to_sleep = True
        goodnight = lines["sleep"] if config.CHARACTER else house_voice.goodnight(time.localtime().tm_hour)
        print(f"{config.ROBOT_NAME} [sleepy]: {goodnight}")
        if tracker is not None and tracker.enabled:
            await set_tracking(False)   # stop following now, not after the goodnight line
        await send_to_robot({"type": "emotion", "name": "sleepy"})
        await say(goodnight)
        await fall_asleep()
        awake_until = 0.0  # say() doesn't touch it, but be explicit
        return
    if woke:
        # Heard his name: eyes open, head back to eye level. Not when he was told where to look (head_held) or is
        # watching something: "hey Rocky, tell me when this pot boils" mustn't lift his eyes off the pot.
        await wake_up()
        await send_to_robot({"type": "emotion", "name": "surprised"})
        if (tracker is None or not tracker.tracking) and not head_held and not watcher.active:
            await send_to_robot({"type": "tilt", "deg": 0})
            if tracker is not None:
                tracker.note_pose(tilt=0)
    if woke and not question:
        # Just "hey Rocky" — wait for the actual question.
        await say(lines["wake"])
        awake_until = time.time() + config.AWAKE_SECONDS
        return
    if await _introductions(question):
        return
    # Phase 2 Fast Path: intercept deterministic smart-home, timer, and quick list commands (<300ms, no LLM call).
    active_room = hub_registry.active_room or config.DEFAULT_ROOM_ID
    if await _quick_answer(question, active_room):
        return
    finished = await converse(_said_by(question), ended_at, heard_at)
    while not finished:
        # He was cut off while thinking: wait for the rest of the sentence
        # and answer the whole thing once.
        item = await _next_heard()
        if item is None:
            print("  (didn't catch the rest — answering what I heard)")
            finished = await converse(_said_by(question))
            continue
        text, started_at, ended_at, heard_at = item[:4]
        _, more = strip_wake_word(text)
        print(f"{_speaker_label()}: {text}")
        question = f"{question} {more}".strip()
        eyes.last_heard = question
        awake_until = time.time() + config.AWAKE_SECONDS
        finished = await converse(_said_by(question), ended_at, heard_at)


async def console_loop() -> None:
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:  # EOF
            break
        if not await handle_console_line(line):
            break


async def main() -> None:
    print(f"{config.ROBOT_NAME} brain server — model {config.MODEL}")
    print(f"listening for the robot on ws://0.0.0.0:{config.PORT}")
    eyes.state_provider = console_state
    eyes.command_handler = console_command
    eyes.serve(config.LIVE_VIEW_PORT, config.LIVE_VIEW_BIND)
    print(f"live view + controls: http://localhost:{config.LIVE_VIEW_PORT}/  (this computer only; the launcher's "
          f"dashboard on :8766 adds settings and a Start button)")
    print(f"companion web UI:     http://localhost:{config.LIVE_VIEW_PORT}/?mode=dashboard  |  /?mode=mirror")
    if not os.environ.get("ROBOT_TOKEN"):
        print("WARNING: ROBOT_TOKEN is not set in server/.env — the robot will be refused")
    global tracker, brain, main_loop, perception, body, dancer, voice_backend, show_and_tell
    apply_settings(settings.load())
    loop = asyncio.get_running_loop()
    main_loop = loop
    timer_manager.loop = loop   # timers the model starts from its worker thread ring here
    show_and_tell = ShowAndTellPipeline(capture_fn=lambda _room: best_picture(wait=1.5))
    brain = RobotBrain(
        ABILITIES, quick=computer.QUICK,
        extra_tools=lambda: computer.tools(computer.controller) + TOOL_SCHEMAS + (
            [focus_mode.TOOL, watch_mode.TOOL] if decisions.available() else []),   # both need the Decisions API
        # Pictionary: he never names the drawing up now, and says nothing before checking a guess (he'd guess the
        # result, or the answer)
        unsayable=lambda sentence: game.playing and pictionary.names(game.secret, sentence),
        wordless=lambda: {"pictionary"} if game.playing else set(),
        context_provider=_build_brain_context)
    voice_backend = create_voice_backend(
        config.VOICE_BACKEND,
        brain=brain,
        tts_stream=mouth.stream,
        leveler_factory=mouth.Leveler,
    )
    timer_manager.on_fire = _on_timer_fire
    timer_manager.on_start = lambda rec: play_trick("spell", _clock_text(rec.duration_s), 2500)   # "5:00"
    timer_manager.on_change = lambda _timers: _broadcast_hub_state()
    reminder_manager.on_fire = _on_reminder_fire

    def _on_wake_grant(res) -> None:
        _sync_active_robot()
        timer_manager.handoff_room(res.winner.room_id)

    wake_arbitrator.on_result = _on_wake_grant
    tracker = Tracker(eyes, lambda p, t, on: loop.call_soon_threadsafe(head_moves.put_nowait, (p, t, on)))
    body = Body(send_to_robot, tracker)
    body.energy = mood.now().energy
    task_tracker.on_complete = lambda _task: feel("task_done")
    dancer = Dancer(send_to_robot, tracker)
    dancer.ready = lambda: not thinking and not speaking_now()
    dancer.before = _before_dancing
    body.allowed = lambda: ((robot_socket is not None or bool(hub_registry.all_clients()))
                            and time.time() < awake_until and not tracker.enabled
                            and current_emotion != "sleepy" and not dancer.dancing
                            and not watcher.active)   # watching: his eyes stay on it
    eyes.has_annotator = True
    perception = Perception(eyes, lambda name: asyncio.run_coroutine_threadsafe(gesture_seen(name), loop))
    perception.awake = lambda: time.time() < awake_until
    perception.paused = lambda: ((ears is not None and ears.transcribing) or body.moving()   # (moving: blur, fake waves)
                                 or time.time() < roam_moving_until or dancer.dancing)
    perception.enabled = config.PERCEPTION
    tracker.perception = perception   # its boxes go on the live view
    focus.frame = eyes.latest
    focus.busy = focus_busy
    focus.react = focus_react
    watcher.frame = eyes.latest
    watcher.busy = lambda: focus_busy() or body.moving()
    watcher.listening = lambda: ears is not None and ears.hearing
    watcher.aim = watch_aim
    watcher.react = watch_react
    perception.start()
    tracker.start()
    print("face tracking:", "on" if config.TRACKING else f"off — say \"{config.ROBOT_NAME}, track me\" or type `track on`")
    print("type `ask <question>` to talk to the brain right now\n")
    # Multi-client hub: authentication is strictly enforced via ROBOT_TOKEN on the first message
    # (`hello` or `register`), allowing ESP32 robots, mock WS clients, and LAN web clients to connect.
    async with websockets.serve(handle_robot, "0.0.0.0", config.PORT, max_size=1024 * 1024,
                                process_request=serve_web_client):  # snapshots ~40-300 KB
        voice_task = asyncio.create_task(voice_loop())
        doze_task = asyncio.create_task(doze_loop())
        head_task = asyncio.create_task(head_loop())
        mic_task = asyncio.create_task(mic_watch())
        presence_task = asyncio.create_task(presence_loop())
        reminder_task = asyncio.create_task(reminder_loop())
        journal_task = asyncio.create_task(journal_loop())
        initiative_task = asyncio.create_task(initiative_loop())
        screens_task = asyncio.create_task(screens_loop())
        faces_task = asyncio.create_task(faces_loop())
        if config.LISTEN_ON_START:
            await start_listening()
        try:
            await console_loop()
        finally:
            wake_arbitrator.cancel()
            timer_manager.shutdown()
            reminder_manager.close()
            task_tracker.close()
            memory_store.save_mood(mood.now())
            memory_store.close()
            voice_task.cancel()
            doze_task.cancel()
            head_task.cancel()
            mic_task.cancel()
            presence_task.cancel()
            reminder_task.cancel()
            journal_task.cancel()
            initiative_task.cancel()
            screens_task.cancel()
            faces_task.cancel()
            if ears is not None:
                stop_listening()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
