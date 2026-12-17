"""Local, restart-persistent provider hold and watchdog metadata.

No provider access, journal mutation or credentials in this module.
"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import time


class RecoveryStateError(RuntimeError):
    pass


def atomic_json(path, value):
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


class ProviderHold:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self.until = 0.0
        self.streak = 0
        self.denied = False
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                self.until = float(data['until'])
                self.streak = data['streak']
                self.denied = data['denied']
                if (not math.isfinite(self.until) or self.until < 0
                        or type(self.streak) is not int or self.streak < 0
                        or type(self.denied) is not bool):
                    raise ValueError()
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise RecoveryStateError('provider_hold_invalid') from exc

    def _save(self):
        atomic_json(self.path, dict(until=self.until, streak=self.streak, denied=self.denied))

    def remaining(self):
        return max(0, math.ceil(self.until - self.clock()))

    def fail(self, *, minimum=0, denied=False):
        self.streak += 1
        delay = 20 if self.streak <= 2 else 60 if self.streak <= 5 else 120
        self.until = max(self.until, self.clock() + max(delay, minimum))
        self.denied = self.denied or denied
        self._save()

    def extend(self, *, minimum=0, denied=False):
        self.until = max(self.until, self.clock() + minimum)
        self.denied = self.denied or denied
        self._save()

    def success(self):
        if self.denied:
            return
        if self.until or self.streak:
            self.until = 0.0
            self.streak = 0
            self._save()


def retry_after_seconds(value, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    try:
        try:
            delay = int(value)
        except (ValueError, TypeError):
            delay = math.ceil((parsedate_to_datetime(value) - now).total_seconds())
        return max(120, delay)
    except (ValueError, TypeError, OverflowError):
        return 120


def heartbeat(result, *, phase='cycle', now=None, pid=None):
    now = datetime.now(timezone.utc) if now is None else now
    return dict(result, heartbeat_at=now.isoformat(),
                watcher_pid=os.getpid() if pid is None else pid,
                watchdog_phase=phase)


def booking_marker(state):
    return state / 'booking-inflight.json'


class BookingGateBusy(RuntimeError):
    pass


class BookingGate:
    """Cross-process lock; Windows FileStream.Lock uses the same byte range."""
    def __init__(self, path):
        self.path = path
        self.stream = None

    def __enter__(self):
        try:
            self.stream = self.path.open('a+b')
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
            raise BookingGateBusy('booking_watchdog_gate_busy') from exc
        return self

    def __exit__(self, *_):
        # Closing the OS handle releases the lock, including after process death.
        self.stream.close()
        self.stream = None


def acceptance_read_only(state):
    """Presence only: never auto-clear this deliberate maintenance mode."""
    return (state / 'acceptance-read-only.json').exists()
