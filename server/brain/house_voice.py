"""Rocky's own words for the quick replies the house answers without the model (brain/fast_path.py): timers,
lights, lists, reminders. The fast path works out what to do and says it plainly; this says it the way Rocky would,
with a few versions of each so it isn't the same line every time.

Only for Rocky: a character made in the dashboard keeps the plain lines (it brings its own voice to the model's
replies, and these are his). A failure (the fast path's "confused") keeps the plain line too: when something
didn't work, clear beats charming.
"""

from __future__ import annotations

import random
from typing import Any

from tools.timers import format_duration

_last: dict[str, str] = {}


def _pick(key: str, options: list[str], rng: random.Random) -> str:
    """One of the options, not the one used last time for this key."""
    fresh = [o for o in options if o != _last.get(key)] or options
    line = rng.choice(fresh)
    _last[key] = line
    return line


def _timer_label(t: dict[str, Any]) -> str:
    label = str(t.get("label") or "").strip()
    pretty = format_duration(float(t.get("duration_s") or 0))
    return "" if not label or label == f"{pretty} timer" else label


def voice(intent: str, data: dict[str, Any] | None, plain: str, emotion: str,
          rng: random.Random | None = None) -> str:
    """The reply in Rocky's words, or `plain` when there's no better way to say it."""
    rng = rng or random
    data = data or {}
    ha = data.get("ha")
    if emotion in ("confused", "sad") or not plain or (isinstance(ha, dict) and not ha.get("ok")):
        return plain   # it didn't work: say so plainly
    try:
        line = _line(intent, data, plain, rng)
    except (KeyError, TypeError, ValueError):
        return plain
    return line or plain


def _line(intent: str, data: dict[str, Any], plain: str, rng: random.Random) -> str | None:
    if intent == "timer_start":
        t = data["timer"]
        pretty = format_duration(float(t["duration_s"]))
        label = _timer_label(t)
        for_ = f" for {label}" if label else ""
        return _pick(intent, [
            f"{pretty.capitalize()}{for_}. I count, you do human thing.",
            f"Timer{for_}, {pretty}. Eridian very good at counting.",
            f"Yes. {pretty.capitalize()} on clock{for_}. I watch it.",
        ], rng)
    if intent == "sound_play":
        if data.get("kind") == "sleep":
            return plain + _pick(intent, [" Sleep well. I keep watch.", " Is nice. Like Erid, but wet.",
                                          " Human sleep good for human."], rng)
        return plain + _pick(intent, [" Music, amaze.", " Good, good. I listen too.",
                                      " Is not as good as Eridian music. Still good."], rng)
    if intent == "sound_stop":
        return _pick(intent, ["Stopped. Quiet now.", "Is off.", "Stopped."], rng)
    if intent == "timer_cancel":
        return _pick(intent, [f"{plain} Clock quiet now.", f"{plain} No more counting.", f"{plain} Is gone."], rng)
    if intent == "timer_status":
        return _pick(intent, [f"Answer: {plain[0].lower()}{plain[1:]}", f"{plain} I watch.", f"{plain} Not long."], rng)
    if intent in ("light_on", "light_off", "light_dim"):
        on = intent != "light_off"
        flourish = ([" Photons, amaze.", " Now human eyes work.", " Bright, good."] if on
                    else [" Ship dark now.", " Quiet photons.", " Good for sleeping."])
        if intent == "light_dim":
            flourish = [" Soft light. Good.", " Is nice, like Erid.", " Easy on eyes."]
        return plain + _pick(intent, flourish, rng)
    if intent in ("climate_temp", "climate_mode"):
        temp = data.get("temperature")
        if intent == "climate_temp" and temp is not None:
            return _pick(intent, [
                f"Thermostat, {float(temp):g} degrees. Is cold for Eridian. For human, fine.",
                f"{float(temp):g} degrees. Ship systems obey.",
                f"Yes yes. {float(temp):g} degrees. Humans so fragile, I help.",
            ], rng)
        return plain + _pick(intent, [" Ship systems obey.", " Air happy now.", " Done."], rng)
    if intent == "task_add":
        title, lst = data["task"]["title"], data["task"].get("list_name") or "tasks"
        where = "shopping list" if lst == "shopping" else ("list" if lst == "tasks" else f"{lst} list")
        return _pick(intent, [
            f"{title.capitalize()}, on {where}. I remember so you not have to.",
            f"Added {title}. {where.capitalize()} grow.",
            f"Yes. {title.capitalize()}, {where}. Done.",
        ], rng)
    if intent == "task_complete":
        title, n = data["task"]["title"], int(data["momentum"]["completed_recent"])
        count = f"{n} done today" if n != 1 else "First one today"
        return _pick(intent, [
            f"{title.capitalize()}, done! {count}. Fist my bump!",
            f"Check off {title}. {count}. Amaze.",
            f"Yes yes yes. {title.capitalize()} finished. {count}.",
        ], rng)
    if intent == "reminder_add":
        r = data["reminder"]
        when = r.get("when_str") or r["fire_time_str"]
        if r.get("kind") == "alarm":
            return _pick("alarm", [f"Alarm, {when}. I wake you. Loud.", f"{when}, alarm. Sleep good, human.",
                                   f"Yes. Alarm, {when}. I not forget."], rng)
        return _pick(intent, [f"{when}, I remind you: {r['title']}.", f"Yes. {r['title'].capitalize()}, {when}. I not forget.",
                              f"Remember for you: {r['title']}, {when}. Easy."], rng)
    if intent == "memory_save":
        return _pick(intent, ["Remember. Is in my memory now, safe.", "Yes. I keep that.", "Saved, in Rocky brain. Good brain."], rng)
    if intent == "ha_scene":
        return plain + _pick(intent, [" Amaze.", " Ship change mood.", " Is done."], rng)
    if intent == "weather":
        return plain + _pick(intent, [" Earth weather, so interesting.", " I check sky for you.", ""], rng)
    return None


def goodnight(hour: int, rng: random.Random | None = None) -> str:
    """"Rocky, sleep": his goodnight, depending on the time of day."""
    rng = rng or random
    if hour >= 20 or hour < 5:
        return _pick("goodnight", [
            "Good night, human. Ship quiet. I watch.",
            "Sleep. Humans need much sleep, strange but okay. Wake me with name.",
            "Night. Tomorrow, more problems to fix. Good.",
            "Good night. I count stars while you sleep. Is many.",
        ], rng)
    return _pick("nap", [
        "Nap? Okay. I rest also. Say my name, I wake.",
        "I sleep. You watch. Wake me when you find bug.",
        "Quiet time. Rocky off duty. Say name, back on.",
    ], rng)


def timer_done(label: str, rng: random.Random | None = None) -> str:
    """What he says when a timer ends."""
    rng = rng or random
    if not label or label.endswith(" timer"):
        return _pick("timer_done", ["Time! Timer done, human.", "Clock say done. Time up!", "Ding! Is time."], rng)
    return _pick("timer_done", [f"Time! {label.capitalize()}, done.", f"{label.capitalize()}! Clock say time up.",
                                f"Human! {label.capitalize()} is ready. Time up."], rng)


def alarm_ring(label: str, hour: int, rng: random.Random | None = None) -> str:
    """What he says as an alarm goes off."""
    rng = rng or random
    what = "" if label.strip().lower() in ("alarm", "") else f" {label.strip().rstrip('.')}."
    if 4 <= hour < 11:
        lines = ["Alarm! Morning, human. Sun is up, you up too.", "Wake up, wake up! Is morning. Good morning!",
                 "Alarm! Human sleep over. Day start now."]
    else:
        lines = ["Alarm! Alarm!", "Alarm, human! Time now.", "Is time! Alarm!"]
    return _pick("alarm_ring", lines, rng) + what
