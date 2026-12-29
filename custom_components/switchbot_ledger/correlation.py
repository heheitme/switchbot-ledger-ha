"""Correlate Ultra keypad verification records with observed motor state."""

from dataclasses import replace

from .const import EVENT_UNLOCK
from .lock_log import LockLogEntry

# Use receipt time, because the device's clock can drift from HA's clock.
CORRELATION_WINDOW = 15
COMPLETION_WINDOW = 8

LOCKED, UNLOCKED, LOCKING, UNLOCKING = range(4)


class UltraUnlockCorrelation:
    """Track evidence for one unlock cycle, without issuing lock commands."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.confirmed_at: float | None = None
        self.candidates: dict[str, tuple[LockLogEntry, float]] = {}
        self.native: LockLogEntry | None = None
        self.ambiguous = False
        self.emitted: LockLogEntry | None = None

    def observe(self, status: int, now: float) -> None:
        """Require an actual locked/unlocking -> unlocked transition."""
        previous = self.status
        self.status = status
        if status == previous:
            return
        if status in (LOCKED, LOCKING) or status not in (UNLOCKING, UNLOCKED):
            self.confirmed_at = None
            self.candidates.clear()
            self.ambiguous = False
            self.native = None
            # A physical relock starts a new operation, even without a log.
            self.emitted = None
        elif status == UNLOCKED:
            if previous in (LOCKED, UNLOCKING):
                self.confirmed_at = now
            else:
                self.confirmed_at = None
                self.candidates.clear()
                self.ambiguous = False
        elif previous != LOCKED:
            self.confirmed_at = None
            self.candidates.clear()
            self.ambiguous = False
            self.native = None

    def ingest(self, entries: list[LockLogEntry], now: float) -> None:
        """Remember newly received verification records only during a cycle."""
        self.candidates = {
            raw: pair for raw, pair in self.candidates.items()
            if now - pair[1] <= CORRELATION_WINDOW
        }
        if self.confirmed_at is not None and now - self.confirmed_at > CORRELATION_WINDOW:
            self.confirmed_at = None
            self.candidates.clear()
        if self.status != UNLOCKING and self.confirmed_at is None:
            return
        for entry in entries:
            if entry.is_ultra_verification:
                self.candidates.setdefault(entry.raw, (entry, now))
                if len(self.candidates) > 1:
                    self.ambiguous = True

    @staticmethod
    def same_operation(first: LockLogEntry, second: LockLogEntry) -> bool:
        """Match a delayed completion to its previously verified credential."""
        return (
            second.action == EVENT_UNLOCK
            and first.source == second.source
            and first.keypad_id == second.keypad_id
            and (second.credential is None or first.credential == second.credential)
            and (second.slot is None or first.slot == second.slot)
            and abs(first.timestamp - second.timestamp) <= COMPLETION_WINDOW
        )

    def accept_native(self, entry: LockLogEntry) -> bool:
        """Keep native events, suppress a delayed matching completion."""
        if entry.action != EVENT_UNLOCK:
            # Discard verifications that precede a newly read lock record.
            self.candidates = {
                raw: pair for raw, pair in self.candidates.items()
                if pair[0].timestamp > entry.timestamp
            }
            self.emitted = None
            return True
        if self.emitted is not None and self.same_operation(self.emitted, entry):
            return False
        self.native = entry
        return True

    def confirmed_unlock(self, now: float) -> LockLogEntry | None:
        """Emit once for an unambiguous, recently confirmed keypad unlock."""
        self.ingest([], now)
        if self.status != UNLOCKED or self.confirmed_at is None:
            return None
        if self.ambiguous or len(self.candidates) != 1:
            return None
        entry, received_at = next(iter(self.candidates.values()))
        if abs(received_at - self.confirmed_at) > CORRELATION_WINDOW:
            return None
        if self.native is not None:
            # A native completion (even from another source) is stronger
            # evidence than a verification record. Do not attribute that
            # physical transition to a second credential.
            return None
        self.confirmed_at = None
        self.candidates.clear()
        self.emitted = replace(entry, action=EVENT_UNLOCK)
        return self.emitted


def ultra_status(manufacturer_data: bytes) -> int | None:
    """Decode the Ultra motor status from the same bit field as PySwitchbot."""
    if len(manufacturer_data) < 12:
        return None
    return (manufacturer_data[7] & 0x78) >> 3
