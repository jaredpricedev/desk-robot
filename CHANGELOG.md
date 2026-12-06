# Changelog

Each version of the robot is a git tag and a GitHub Release. `main` is the
latest work. A video matches the tagged version it was made with.

## Unreleased

Software and firmware 0.5.0:

- Eye tricks: his eyes can do things real eyes can't. They melt into words
  and objects, turn their pupils into hearts or stars, count down, show the
  time, orbit and leapfrog each other, peek in from off screen, bounce, ooze
  into one eye and split, barrel-roll, stack, melt into puddles, become a
  scanning visor, a spinner or equalizer bars, and glitch. Seventeen in all,
  on the robot's 128x64 OLED and on the web faces alike.
- He uses them himself: a trick tag in a reply (`[icon:bulb]`,
  `[spell:YES]`), the visor while he looks at a picture, a spinner when an
  answer is slow, a timer's length when it starts and TIME'S UP when it
  ends, and a small one by himself now and then when nothing's going on.
- Reactions: every emotion has two eye tricks (`REACTIONS` in
  `server/brain/eye_tricks.py`), and about one reply in three his eyes do
  one as he starts talking.
- The dashboard has an Eye tricks card, the firmware a `trick` serial
  command, and http://localhost:8767/web/tricks.html shows every trick.
- His mood moves now. His replies, what you say to him (thanks, or "shut
  up"), waves, finished tasks and focus mode nudge his energy, curiosity,
  sass and strictness about focus, and it settles back over time, his
  energy following the time of day. It colors how he talks, how often his
  eyes react and how much his head sways, and the dashboard shows it.
- Every emotion has three looks now, in every built-in pack, and he picks a different one from last
  time each time he shows it: crescent, bright or squeezed for happy,
  droopy, puppy or slanted for sad, and so on. Face packs can give an
  emotion up to four looks ("variants"). The Faces tab shows them and lets
  you add and edit them in your own packs, and the robot and the web faces
  always show the same one.
- He lives in the whole house. He knows he's in the robot, the mirror and the
  dashboard, and which room a question came from. He runs the lights, timers
  and lists as ship systems, and the quick home replies are in his own words.
- He remembers. After a conversation, his journal writes down what you did,
  facts about the people in the house, running jokes, and things to ask
  about later. He counts the days you've talked, says hello each day, and
  marks milestones. Over weeks he goes from curious to old crewmate.
- He speaks up on his own, when it's worth it. He says hello when you turn
  up (with the day's weather and next event the first time), asks how
  things went, and mentions when rain moves in. He's quiet at night, in
  focus sessions and mid-conversation, and says at most one line every 20
  minutes.
- The magic mirror: open `http://<brain>:8765/mirror?room=hallway&token=…` on
  any screen in the house. It shows the weather, today's calendar, timers,
  lists and reminders, hears "hey Rocky" through its own microphone and
  answers from its own speaker. Timers set there ring there, and he speaks
  up wherever you last talked to him. A question both the robot and the
  mirror heard is answered once.
- He knows who's talking. "Rocky, my name is Sam": he learns Sam's voice
  from the next few things they say, and their face from the robot's camera.
  His memories, the days you've talked and the things to ask about later are
  kept per person, a voice he doesn't know is a guest, and he says hello by
  name to whoever walks in. "Who am I?", "learn my voice", "forget my voice".
  Runs on your computer; the models (about 30 MB) download the first time.
- Music and sleep sounds: "play some jazz" plays one of nine SomaFM radio
  stations, "play rain sounds for an hour" one of seven sleep sounds made on
  the brain. On the mirror you asked at, or the robot (radio there needs
  ffmpeg on the brain). Stop, pause, resume, louder, quieter, what's playing.
- Alarms that repeat ("every weekday at 7", "Mondays and Thursdays"), on a
  named day ("Saturday at 9am"), and ring until you say "I'm up" or
  "snooze". Reminders repeat too.
- The forecast for any day this week ("will it rain tomorrow?", "this
  weekend?"), and four days of it on the mirror.
- The news: NPR's headlines read out, by topic, or their five-minute
  bulletin played.
- "Put lunch with Sam on my calendar tomorrow at noon": into the brain's own
  calendar, or a Home Assistant one (`HA_CALENDAR`).
- Locks through Home Assistant: "lock the front door", "lock up". Unlocking
  by voice is off unless you set `UNLOCK_BY_VOICE` to `pin` or `household`.
- Routines: "good morning", "good night", "I'm leaving", "I'm home", and
  your own in `server/routines.json`.
- Firmware: the robot keeps listening while it plays music.
- Fixed: "start DJ mode" was sent to Home Assistant.
- Fixed: a slow Home Assistant held up everything else for seconds.
- Fixed: after a question at the mirror or dashboard, the robot stopped
  hearing you until it reconnected.
- Fixed: lists on the screens emptied each time a device connected.
- Fixed: timers set by the model in conversation never rang.
- His faces are just eyes now: no mouth in any built-in pack. They stretch a little with his
  voice instead.

## v2.2 - 2026-11-24

Software:

- "Tell me when": "Rocky, tell me when the cat comes back", "tell me when
  someone comes in". He watches wherever his head points (or turns there
  first if you say where it is), and every 3 seconds asks OpenAI's
  Decisions API one yes-or-no question about the camera picture. It only
  counts after a check where it isn't so yet, so you walking out doesn't
  set off "someone comes in". He tells you in his own words and reminds
  you if you don't answer; something urgent he keeps saying, more panicked
  each time, until you answer. "Rocky, stop watching" stops it. Uses the
  same optional `OPENAI_API_KEY` as focus mode, about 1 cent per 10
  minutes.
- Drawing: "Rocky, draw a spaceship". The language model draws it as
  simple line art and it appears stroke by stroke on his face.
- Pictionary: "Rocky, let's play Pictionary". He draws something secret,
  you guess, he keeps score. He doesn't know the answer himself until you
  guess, so chatting mid-game can't give it away.
- Rocky is a problem-solving helper now: he dives into whatever you're
  working on, and no longer checks on your sleep, food or breaks unless you
  bring it up.
- "Look a little more down" moves from where his head already is, and
  "head down" said again goes further down.
- The dashboard's Restart button can't start two brains at once any more.
- A long ability call cut off mid-reply no longer breaks the next question.

Firmware 0.4.4 (needed for drawing and Pictionary):

- The face screen shows a picture from the brain in place of his eyes.
  `draw test` on the serial monitor shows a test picture.

Updating from v2.1: pull and restart the brain. No new Python packages.
Reflash for drawing and Pictionary; everything else works on 0.4.3.

## v2.1 - 2026-11-06

Software:

- Focus mode: "Rocky, help me focus for 25 minutes", or the Focus card on
  the dashboard. He watches you, and when you pick up your phone he turns to
  you and tells you off, in character, more dramatically if you keep at it.
  He approves when you put it down and tells you how it went at the end.
  During a session he answers nothing he hears, so you can talk to people;
  "hey Rocky, stop focus" ends it early. The phone check is OpenAI's
  Decisions API on the camera frame every 3 seconds (an optional
  `OPENAI_API_KEY`, about 3 cents a 25-minute session).
- The dashboard's hearing strip shows Rocky's own voice rising and falling
  while he talks (it was a flat red line).
- A question about a part you're working with ("which way does this LED
  go?") is answered from what he knows, without turning to look.

Firmware 0.4.3 (optional: nothing in the brain needs it):

- The robot tells the brain how it's been when it connects: why it last
  restarted, its WiFi signal, how often WiFi and the link dropped and why,
  and any freeze of its main loop. The brain prints it on the "robot
  connected!" line, so a dropped connection explains itself.

Updating from v2.0: pull, restart the brain, and add `OPENAI_API_KEY` to
`server/.env` if you want focus mode. No new Python packages. Reflash only
for the diagnostics.

## v2.0 - 2026-10-22

Hardware:

- New 3D-printed neck and head with MG90S servos: pan geared up 38:30
  (±95°), tilt ±85°, the 2.42" SSD1309 screen, the camera on its side in
  the head, the Dayton CE32A-8 speaker and the amp in the head, power in at
  the base. Replaces the off-the-shelf SG90 bracket.
- Custom head and base boards in place of the perfboards (the board files
  are in the hardware bundle; the connections are in the README).

Software:

- Clock and weather screen while Rocky is asleep, run by the robot itself.
- Dashboard (`server/launcher.py`, http://localhost:8766/): live view,
  settings saved in `server/settings.json`, face packs, server log, and a
  Start / Stop button for the brain.
- Face packs: twelve emotions, four built-in looks, your own made in the
  dashboard.
- Personalities: make new characters in the dashboard from a short
  description (name and wake word, Fish Audio voice, Fish's Drama 3 model
  for sighs, laughs and whispers). Rocky stays the default.
- Seeing: a picture with every question, sharp stills when he looks, and
  a local model that finds faces so he can follow you. A wave wakes him.
- Voice tuned for the CE32A-8 (bass cut at 300 Hz, peaks kept under the
  amp's clean limit).
- Language model: Claude Haiku 5.5 (was Haiku 4.5).
- Assembly mode (BOOT button) centres both servos for fitting the gears.
- Body language: small head moves with his emotion while he talks, and a
  thinking glance; still while asleep, tracking, or taking a picture.
- Computer control (off until you switch it on): he can search the web
  and open sites on any computer, and on a Mac open apps, play music,
  change the volume and run Shortcuts you allow.
  [docs/computer-control-windows.md](docs/computer-control-windows.md)
  has ideas for the rest on Windows.
- Robot link: a robot that restarts reconnects at once, the firmware joins
  the strongest access point and adapts its speaker buffer, and the
  connection token is checked more strictly.

## v1.0 - 2026-09-22

The robot in the videos: XIAO ESP32S3 Sense, OLED face, off-the-shelf
pan/tilt bracket with SG90 servos, camera, PDM mic, MAX98357A amp and
speaker; Python brain on your computer with wake word, speech-to-text,
a language model, and a cloned voice.

- Fixed: the voice was crackly on the robot's speaker since the release
  prep on 2026-09-17. Back to the original (2026-09-06) voice pipeline:
  the original loudness and gain cap, and a limiter that turns loud
  chunks down instead of clipping them. The bass-cut and presence
  sliders are still on the console, off by default.
