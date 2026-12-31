"""Watches the clock (alarms) and the calendars, in the assistant only.

One thread rings, one after the other; a second one refreshes the calendars,
so a slow calendar service never delays an alarm.
"""

from __future__ import annotations

import threading
import time

from ..logger import logger
from . import delivery, feeds, reminders, store


TICK_SECONDS = 1.0
BUSY_RETRY_SECONDS = 15.0
# After a restart or a corrected clock an entry this late is not useful any
# more; one that waits for a conversation or call to end gets more time.
LATE_SECONDS = 15 * 60
WAIT_SECONDS = 60 * 60
AGAIN_SECONDS = 5 * 60
ATTEMPTS = {'alarm': 4, 'reminder': 2}
SNOOZE_MINUTES = 10
# "Snooze" without naming an alarm means the one that went off this recently.
RECENT_SECONDS = 30 * 60


class Scheduler:
    def __init__(self, *, path=None, deliver=None, clock=time.time):
        self._path = path or store.PATH
        self._deliver = deliver or delivery.deliver
        self._clock = clock
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._stamp: int | None = None
        self._entries: list[dict] = []
        self._not_before: dict[str, float] = {}
        self._waiting: set[str] = set()
        self._recent: tuple[str, float] | None = None
        self._looked = 0.0

    def start(self) -> None:
        for name, target in (('agenda', self._run), ('agenda-feeds', self._feeds)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout=1.0)

    def _run(self) -> None:
        failing = False
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
                failing = False
            except Exception as exc:  # an alarm clock must survive anything
                if not failing:
                    logger.error(f'Agenda check failed: {exc}')
                failing = True

    def _feeds(self) -> None:
        while not self._stop.is_set():
            try:
                failed = feeds.refresh()
                if failed:
                    logger.warning(f'Calendars not refreshed: {", ".join(failed)}')
                store.forget_finished(path=self._path)
            except Exception as exc:
                logger.warning(f'Calendar refresh failed: {type(exc).__name__}')
            self._stop.wait(feeds.REFRESH_SECONDS)

    def _load(self) -> list[dict]:
        try:
            stamp = self._path.stat().st_mtime_ns
        except FileNotFoundError:
            stamp = None
        if stamp != self._stamp:
            self._entries = store.load(self._path) if stamp is not None else []
            self._stamp = stamp
        return self._entries

    def tick(self) -> None:
        store.use_current_zone()
        now = self._clock()
        self._look_at_events(now)
        waiting = []
        for entry in self._load():
            moment, extra = store.due(entry, now)
            if moment is not None:
                waiting.append((moment, extra, entry))
        for moment, extra, entry in sorted(waiting, key=lambda item: item[0]):
            if self._stop.is_set():
                return
            if time.monotonic() >= self._not_before.get(entry['id'], 0):
                self._go_off(entry, moment, extra)

    def _look_at_events(self, now: float) -> None:
        """Reminders of calendar events; a problem there never stops an alarm."""
        if 0 <= now - self._looked < reminders.LOOK_SECONDS:
            return
        self._looked = now
        try:
            reminders.pass_on(now, path=self._path)
        except Exception as exc:
            logger.warning(f'Event reminders not checked: {type(exc).__name__}')

    def _go_off(self, entry: dict, moment: float, extra: bool) -> None:
        entry_id = entry['id']
        name = entry.get('label') or entry['time']
        limit = WAIT_SECONDS if entry_id in self._waiting else LATE_SECONDS
        try:
            if self._clock() - moment > limit:
                logger.warning(f'Missed {entry["kind"]} "{name}": too late now.', '⏰')
                self._waiting.discard(entry_id)
                store.settle(
                    entry_id, moment, 'missed', now=self._clock(), path=self._path
                )
                return
            if entry_id not in self._waiting:
                logger.info(f'{entry["kind"].capitalize()} "{name}" goes off.', '⏰')
            self._recent = (entry_id, self._clock())
            result = self._deliver(entry, self._stop)
            if self._stop.is_set() and result != delivery.ANSWERED:
                return
            if result == delivery.BUSY:
                if entry_id not in self._waiting:
                    logger.info(f'"{name}" waits until the audio is free.', '⏰')
                self._waiting.add(entry_id)
                self._not_before[entry_id] = time.monotonic() + BUSY_RETRY_SECONDS
                return
            self._waiting.discard(entry_id)
            self._not_before.pop(entry_id, None)
            self._recent = (entry_id, self._clock())
            self._finish(entry, moment, result)
        except KeyError:
            pass  # removed while it rang

    def _finish(self, entry, moment, result) -> None:
        now = self._clock()
        current = next(
            (e for e in store.load(self._path) if e['id'] == entry['id']), None
        )
        if current is None or current.get('ring_at') != entry.get('ring_at'):
            return  # removed, changed or snoozed during the conversation
        if current.get('handled_until') != entry.get('handled_until'):
            return
        attempts = int(entry.get('attempts') or 0) + 1
        if result == delivery.UNANSWERED and attempts < ATTEMPTS[entry['kind']]:
            logger.info('Nobody answered; trying again in 5 minutes.', '⏰')
            store.ring_at(
                entry['id'],
                now + AGAIN_SECONDS,
                attempts=attempts,
                handled=moment,
                path=self._path,
            )
            return
        store.settle(entry['id'], moment, result, now=now, path=self._path)

    def snooze(self, minutes: float | None = None) -> dict | None:
        """Ring the alarm that just went off again later; None without one."""
        recent = self._recent
        now = self._clock()
        if recent is None or now - recent[1] > RECENT_SECONDS:
            return None
        minutes = min(max(float(minutes or SNOOZE_MINUTES), 1), 180)
        delivery.note_presence()
        try:
            return store.ring_at(
                recent[0], now + minutes * 60, handled=now, path=self._path
            )
        except KeyError:
            return None


_scheduler: Scheduler | None = None


def start() -> None:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler()
        _scheduler.start()


def stop() -> None:
    global _scheduler
    current, _scheduler = _scheduler, None
    if current is not None:
        current.stop()


def snooze(minutes: float | None = None) -> dict | None:
    return _scheduler.snooze(minutes) if _scheduler is not None else None
