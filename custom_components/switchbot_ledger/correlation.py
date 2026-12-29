"""Correlate Ultra keypad verification records with observed motor state."""

from dataclasses import replace

from .const import EVENT_UNLOCK, LOGGER
from .lock_log import PHASE_VERIFIED, LockLogEntry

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
        LOGGER.debug(
            "LEDGER_TRACE motor previous=%s current=%s pending_candidates=%s",
            previous, status, len(self.candidates),
        )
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
                LOGGER.debug("LEDGER_TRACE motor_confirmed_unlocked")
            else:
                LOGGER.debug("LEDGER_TRACE motor_unconfirmed reason=no_prior_locked_or_unlocking")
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
        before = len(self.candidates)
        self.candidates = {
            raw: pair for raw, pair in self.candidates.items()
            if now - pair[1] <= CORRELATION_WINDOW
        }
        if before != len(self.candidates):
            LOGGER.debug(
                "LEDGER_TRACE correlation_expire candidates=%s window=%s",
                before - len(self.candidates), CORRELATION_WINDOW,
            )
        if self.confirmed_at is not None and now - self.confirmed_at > CORRELATION_WINDOW:
            LOGGER.debug(
                "LEDGER_TRACE correlation_expire reason=confirmation_timeout age=%.2f",
                now - self.confirmed_at,
            )
            self.confirmed_at = None
            self.candidates.clear()
        if self.status != UNLOCKING and self.confirmed_at is None:
            if entries:
                LOGGER.debug(
                    "LEDGER_TRACE correlation_skip reason=no_active_cycle status=%s entries=%s",
                    self.status, len(entries),
                )
            return
        for entry in entries:
            if entry.is_ultra_verification:
                self.candidates.setdefault(entry.raw, (entry, now))
                LOGGER.debug(
                    "LEDGER_TRACE candidate timestamp=%s credential=%s slot=%s count=%s",
                    entry.timestamp, entry.credential, entry.slot, len(self.candidates),
                )
                if len(self.candidates) > 1:
                    self.ambiguous = True
                    LOGGER.debug("LEDGER_TRACE correlation_ambiguous count=%s", len(self.candidates))
            elif entry.phase == PHASE_VERIFIED:
                LOGGER.debug(
                    "LEDGER_TRACE candidate_skip reason=unrecognized_verification "
                    "timestamp=%s credential=%s slot=%s",
                    entry.timestamp, entry.credential, entry.slot,
                )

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
            before = len(self.candidates)
            self.candidates = {
                raw: pair for raw, pair in self.candidates.items()
                if pair[0].timestamp > entry.timestamp
            }
            if before != len(self.candidates):
                LOGGER.debug(
                    "LEDGER_TRACE candidate_skip reason=older_than_native_lock count=%s",
                    before - len(self.candidates),
                )
            self.emitted = None
            return True
        if self.emitted is not None and self.same_operation(self.emitted, entry):
            LOGGER.debug("LEDGER_TRACE native_skip reason=matching_inferred_unlock timestamp=%s", entry.timestamp)
            return False
        LOGGER.debug("LEDGER_TRACE native_unlock timestamp=%s source=%s", entry.timestamp, entry.source)
        self.native = entry
        return True

    def confirmed_unlock(self, now: float) -> LockLogEntry | None:
        """Emit once for an unambiguous, recently confirmed keypad unlock."""
        self.ingest([], now)
        if self.status != UNLOCKED or self.confirmed_at is None:
            LOGGER.debug(
                "LEDGER_TRACE correlation_wait reason=no_confirmed_unlock status=%s candidates=%s",
                self.status, len(self.candidates),
            )
            return None
        if self.ambiguous or len(self.candidates) != 1:
            LOGGER.debug(
                "LEDGER_TRACE correlation_wait reason=%s candidates=%s",
                "ambiguous" if self.ambiguous else "no_unique_candidate", len(self.candidates),
            )
            return None
        entry, received_at = next(iter(self.candidates.values()))
        if abs(received_at - self.confirmed_at) > CORRELATION_WINDOW:
            LOGGER.debug(
                "LEDGER_TRACE correlation_skip reason=outside_window delta=%.2f",
                abs(received_at - self.confirmed_at),
            )
            return None
        if self.native is not None:
            # A native completion (even from another source) is stronger
            # evidence than a verification record. Do not attribute that
            # physical transition to a second credential.
            LOGGER.debug("LEDGER_TRACE correlation_skip reason=native_completion_present")
            return None
        self.confirmed_at = None
        self.candidates.clear()
        self.emitted = replace(entry, action=EVENT_UNLOCK)
        LOGGER.debug(
            "LEDGER_TRACE correlation_emit timestamp=%s credential=%s slot=%s",
            entry.timestamp, entry.credential, entry.slot,
        )
        return self.emitted


def ultra_status(manufacturer_data: bytes) -> int | None:
    """Decode the Ultra motor status from the same bit field as PySwitchbot."""
    if len(manufacturer_data) < 12:
        return None
    return (manufacturer_data[7] & 0x78) >> 3
