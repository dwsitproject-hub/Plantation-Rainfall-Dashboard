"""In-app data refresh schedule that runs each slot once across every backend node.

Replaces the host cron line (deploy/*/backend/refresh.sh) when REFRESH_TIMES is set,
so a node needs nothing but its image and settings (no crontab, no server time zone).

Every backend node runs this scheduler. At each slot (e.g. 06:30 and 12:00 local time
on REFRESH_DAYS) the nodes race to insert the slot's row in refresh_schedule_slot; only
the node whose insert succeeds runs the refresh. The refresh itself still takes the
PostgreSQL advisory lock (backend.update_dashboard_data), so it never overlaps a manual
refresh either. If the claiming node dies mid-run, another node takes the slot over once,
after TAKEOVER_AFTER_MINUTES, provided no refresh holds the lock.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from datetime import date, datetime, time, timedelta

from backend import config
from backend.database import repository
from backend.database.db import transaction

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CHECK_SECONDS = 30
TAKEOVER_AFTER_MINUTES = 5
MAX_ATTEMPTS = 2


def parse_times(text: str) -> list[time]:
    times = []
    for item in filter(None, (part.strip() for part in text.split(","))):
        hour, _, minute = item.partition(":")
        try:
            times.append(time(int(hour), int(minute or 0)))
        except ValueError as exc:
            raise config.ConfigError(f"Invalid REFRESH_TIMES entry {item!r}; use HH:MM,HH:MM") from exc
    return sorted(set(times))


def parse_days(text: str) -> set[int]:
    days = set()
    for item in filter(None, (part.strip().lower()[:3] for part in text.split(","))):
        if item not in DAY_NAMES:
            raise config.ConfigError(f"Invalid REFRESH_DAYS entry {item!r}; use mon,tue,...")
        days.add(DAY_NAMES.index(item))
    return days


def due_slots(now: datetime, times: list[time], days: set[int], catch_up: timedelta) -> list[datetime]:
    """Slots at or before now and no older than catch_up, oldest first (now is time-zone aware)."""
    slots = []
    for day in (now.date() - timedelta(days=1), now.date()):
        if day.weekday() not in days:
            continue
        for at in times:
            slot = datetime.combine(day, at, tzinfo=now.tzinfo)
            if slot <= now and now - slot <= catch_up:
                slots.append(slot)
    return slots


def claim(slot: datetime, node: str) -> bool:
    """True if this node now owns the slot (new claim, or takeover of a dead claim)."""
    with transaction() as cursor:
        cursor.execute("""
            INSERT INTO refresh_schedule_slot (slot, claimed_by) VALUES (%s, %s)
            ON CONFLICT (slot) DO NOTHING RETURNING slot
        """, (slot, node))
        if cursor.fetchone():
            return True
        # Takeover: claimed a while ago, not finished, and no refresh holds the lock.
        cursor.execute("""
            UPDATE refresh_schedule_slot
               SET claimed_by = %s, claimed_at = now(), attempts = attempts + 1
             WHERE slot = %s AND finished_at IS NULL AND attempts < %s
               AND claimed_at < now() - make_interval(mins => %s)
               AND NOT EXISTS (SELECT 1 FROM pg_locks
                                WHERE locktype = 'advisory' AND granted
                                  AND classid = %s AND objid = %s AND objsubid = 1)
            RETURNING slot
        """, (node, slot, MAX_ATTEMPTS, TAKEOVER_AFTER_MINUTES,
              repository.REFRESH_LOCK_KEY >> 32, repository.REFRESH_LOCK_KEY & 0xFFFFFFFF))
        return cursor.fetchone() is not None


def finish(slot: datetime, node: str, exit_code: int) -> None:
    with transaction() as cursor:
        cursor.execute("""
            UPDATE refresh_schedule_slot SET finished_at = now(), exit_code = %s
             WHERE slot = %s AND claimed_by = %s
        """, (exit_code, slot, node))


class RefreshScheduler:
    def __init__(self, times: list[time], days: set[int], catch_up: timedelta,
                 node: str | None = None, command: list[str] | None = None) -> None:
        self.times, self.days, self.catch_up = times, days, catch_up
        self.node = node or f"{socket.gethostname()}:{os.getpid()}"
        self.command = command or [sys.executable, "-m", "backend.update_dashboard_data"]
        self.stopping = threading.Event()
        self.process: subprocess.Popen | None = None

    def log(self, message: str) -> None:
        print(f"[refresh-scheduler {self.node}] {message}", flush=True)

    def run_refresh(self) -> int:
        self.process = subprocess.Popen(self.command, cwd=config.PROJECT_ROOT)
        try:
            return self.process.wait()
        finally:
            self.process = None

    def tick(self, now: datetime | None = None) -> list[datetime]:
        """Run every due slot this node wins; returns the slots it ran."""
        ran = []
        for slot in due_slots(now or datetime.now().astimezone(), self.times, self.days, self.catch_up):
            if self.stopping.is_set() or not claim(slot, self.node):
                continue
            self.log(f"running the {slot:%Y-%m-%d %H:%M} refresh")
            code = self.run_refresh()
            if self.stopping.is_set():
                # Stopped mid-run: leave the slot unfinished so another node can take it over.
                self.log(f"stopped during the {slot:%Y-%m-%d %H:%M} refresh; another node may take it over")
                return ran
            finish(slot, self.node, code)
            self.log(f"the {slot:%Y-%m-%d %H:%M} refresh ended with exit code {code}")
            ran.append(slot)
        return ran

    def run_forever(self) -> None:
        self.log(f"refresh at {', '.join(f'{t:%H:%M}' for t in self.times)} on "
                 f"{','.join(DAY_NAMES[d] for d in sorted(self.days))} (local time)")
        while not self.stopping.is_set():
            try:
                self.tick()
            except Exception as exc:  # database briefly unreachable, schema not yet applied, ...
                self.log(f"check failed, retrying in {CHECK_SECONDS} s: {exc}")
            self.stopping.wait(CHECK_SECONDS)

    def stop(self) -> None:
        self.stopping.set()
        process = self.process
        if process and process.poll() is None:
            process.terminate()  # frees the refresh lock at once (its connection closes)


def from_config() -> RefreshScheduler | None:
    times = parse_times(config.REFRESH_TIMES)
    if not times:
        return None
    return RefreshScheduler(times, parse_days(config.REFRESH_DAYS),
                            timedelta(minutes=config.REFRESH_CATCH_UP_MINUTES))


def start() -> RefreshScheduler | None:
    scheduler = from_config()
    if scheduler:
        threading.Thread(target=scheduler.run_forever, name="refresh-scheduler", daemon=True).start()
    return scheduler


if __name__ == "__main__":  # show the next slots (python -m backend.refresh_scheduler)
    scheduler = from_config()
    if not scheduler:
        print("REFRESH_TIMES is empty: the in-app schedule is off.")
    else:
        today = date.today()
        print("Slots:", ", ".join(f"{t:%H:%M}" for t in scheduler.times),
              "on", ",".join(DAY_NAMES[d] for d in sorted(scheduler.days)), f"(today is {DAY_NAMES[today.weekday()]})")
