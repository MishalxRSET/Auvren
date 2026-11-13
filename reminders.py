"""Timers and reminders: "a timer for ten minutes", "remind me at five to call
mum". Kept in SQLite (`<data>/reminders.db`) so they survive a restart; one
that fell due while Auvren was not running is said as soon as he is back,
marked late.

The server polls `due()` and says each one (and sends it to the phone when
nobody is at the laptop). Times are the brain's arguments, checked here:
`in_minutes`, or a clock time `at` ("17:30") with an optional `date`
("2026-11-09"). A clock time already past today means tomorrow.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import data_paths

MAX_PENDING = 50
MAX_TEXT = 200
MAX_AHEAD_DAYS = 366


class ReminderError(Exception):
    """The message is meant to be spoken."""


@dataclass
class Reminder:
    id: int
    due: float
    text: str
    kind: str          # "timer" or "reminder"
    created: float


def _path() -> Path:
    return data_paths.data_dir() / "reminders.db"


def _connect() -> sqlite3.Connection:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY, "
                 "due REAL NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL, "
                 "created REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0)")
    return conn


def when(in_minutes=None, at: Optional[str] = None, date: Optional[str] = None,
         now: Optional[datetime] = None) -> datetime:
    """The due time the arguments describe, or ReminderError."""
    now = now or datetime.now()
    if in_minutes not in (None, ""):
        try:
            minutes = float(in_minutes)
        except (TypeError, ValueError):
            raise ReminderError("How many minutes, sir?") from None
        if not 0 < minutes <= MAX_AHEAD_DAYS * 1440:
            raise ReminderError("That's not a length of time I can set, sir.")
        return now + timedelta(minutes=minutes)
    if not at:
        raise ReminderError("When should I remind you, sir?")
    try:
        hh, mm = (int(x) for x in str(at).strip().split(":")[:2])
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError
    except ValueError:
        raise ReminderError("I didn't catch the time, sir.") from None
    if date:
        try:
            day = datetime.strptime(str(date).strip(), "%Y-%m-%d")
        except ValueError:
            raise ReminderError("I didn't catch the date, sir.") from None
        due = day.replace(hour=hh, minute=mm)
        if due <= now:
            raise ReminderError("That time has already passed, sir.")
    else:
        due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if due <= now:
            due += timedelta(days=1)
    if due - now > timedelta(days=MAX_AHEAD_DAYS):
        raise ReminderError("That's more than a year off, sir.")
    return due


def add(due: datetime, text: str, kind: str = "reminder") -> Reminder:
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    if kind == "reminder" and not text:
        raise ReminderError("What should I remind you about, sir?")
    with closing(_connect()) as conn, conn:
        (count,) = conn.execute("SELECT COUNT(*) FROM reminders WHERE done = 0").fetchone()
        if count >= MAX_PENDING:
            raise ReminderError("You've fifty reminders waiting already, sir.")
        created = time.time()
        cur = conn.execute("INSERT INTO reminders (due, text, kind, created) VALUES (?, ?, ?, ?)",
                           (due.timestamp(), text, kind, created))
        return Reminder(cur.lastrowid, due.timestamp(), text, kind, created)


def pending() -> list[Reminder]:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT id, due, text, kind, created FROM reminders "
                            "WHERE done = 0 ORDER BY due").fetchall()
    return [Reminder(*r) for r in rows]


def due(now: Optional[float] = None) -> list[Reminder]:
    """Everything due, marked done in the same transaction — said once."""
    now = time.time() if now is None else now
    with closing(_connect()) as conn, conn:
        rows = conn.execute("SELECT id, due, text, kind, created FROM reminders "
                            "WHERE done = 0 AND due <= ? ORDER BY due", (now,)).fetchall()
        conn.executemany("UPDATE reminders SET done = 1 WHERE id = ?", [(r[0],) for r in rows])
    return [Reminder(*r) for r in rows]


def cancel(which: str = "") -> list[Reminder]:
    """Cancel by words in the text ("the mum one"), "timer", or "all".
    Nothing said: the next one due."""
    items = pending()
    w = " ".join(str(which or "").lower().split())
    if w in ("all", "everything", "all of them"):
        chosen = items
    elif w in ("timer", "the timer"):
        chosen = [r for r in items if r.kind == "timer"][:1]
    elif w:
        words = [x for x in w.split() if x not in ("the", "my", "one", "reminder", "about", "to")]
        chosen = [r for r in items if words and all(x in r.text.lower() for x in words)]
    else:
        chosen = items[:1]
    if chosen:
        with closing(_connect()) as conn, conn:
            conn.executemany("UPDATE reminders SET done = 1 WHERE id = ?",
                             [(r.id,) for r in chosen])
    return chosen


def say_time(ts: float, now: Optional[datetime] = None) -> str:
    """"5:30 pm", "tomorrow at 7 am", "Monday at 9:15 am" — no %- flags."""
    now = now or datetime.now()
    d = datetime.fromtimestamp(ts)
    h = d.hour % 12 or 12
    clock = f"{h}:{d.minute:02d}" if d.minute else f"{h}"
    clock += " am" if d.hour < 12 else " pm"
    days = (d.date() - now.date()).days
    if days == 0:
        return clock
    if days == 1:
        return f"tomorrow at {clock}"
    if days < 7:
        return f"{d.strftime('%A')} at {clock}"
    return f"{d.day} {d.strftime('%B')} at {clock}"


def say_duration(seconds: float) -> str:
    m = round(seconds / 60)
    if m < 1:
        return f"{max(1, round(seconds))} seconds"
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h, m = divmod(m, 60)
    out = f"{h} hour{'s' if h != 1 else ''}"
    return out + (f" {m} minute{'s' if m != 1 else ''}" if m else "")


def announcement(r: Reminder, now: Optional[float] = None, honorific: str = "sir") -> str:
    now = time.time() if now is None else now
    late = now - r.due > 120
    if r.kind == "timer":
        line = (f"Your {r.text + ' ' if r.text else ''}timer is up, {honorific} — "
                f"{say_duration(r.due - r.created)}.")
    else:
        line = f"A reminder, {honorific}: {r.text}."
    if late:
        line += f" (It was due {say_time(r.due)}; I wasn't running then.)"
    return line
