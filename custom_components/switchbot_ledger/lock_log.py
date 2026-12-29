"""Read and decode the SwitchBot lock's on-device operation log.

The log lives on the lock and is read over the same encrypted BLE channel the
stock PySwitchbot library already uses, so no forked library and no extra
dependency is needed. Two opcodes:

    57 00 14 01 <4-byte base timestamp>   set the read cursor
    57 00 14 05                           read the next entry

Record layout (14 bytes, after the library has decrypted it):

    TS(4, big-endian, UTC) | 00 | phase | device | result | keypad | type | slot | flag | 00 00

Field meanings were established by a controlled test against the SwitchBot app's
own log on 2026-08-30; see the notes in const-level docs below. Anything we have
not seen is reported as ``unknown_0x??`` rather than guessed at.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .const import EVENT_LOCK, EVENT_UNLOCK, LOGGER

CMD_SET_CURSOR = "57001401"
CMD_READ_ENTRY = "57001405"
# The lock answers 1 normally and 6 on success-but-low-battery.
RESULT_OK = {1, 6}

PHASE_COMPLETED = 1
PHASE_VERIFIED = 2
PHASE_DOOR = 3

# byte 6 on phase 1/2 records: what performed the operation.
SOURCES = {
    0x00: "remote",
    0x0F: "keypad",
    0x10: "manual",
    0x16: "lock_button",
}
# payload byte 1: which kind of credential the keypad accepted.
CREDENTIALS = {
    0x01: "pin",
    0x02: "nfc",
    0x03: "fingerprint",
}

RECORD_LEN = 14


def _is_verification_flag(credential_code: int, flag: int) -> bool:
    """Recognize only observed credential flag combinations.

    Ultra fingerprint verifications can carry either 0x00 or 0x01. The
    flag's meaning is unknown; neither value alone confirms an unlock.
    Other credential types retain the existing 0x01 requirement.
    """
    return flag == 0x01 or (credential_code == 0x03 and flag == 0x00)


@dataclass(frozen=True, kw_only=True)
class LockLogEntry:
    """One decoded record from the lock's log."""

    timestamp: int
    phase: int
    source: str
    action: str
    credential: str | None
    slot: int | None
    keypad_id: int | None
    raw: str

    @property
    def is_operation(self) -> bool:
        """Return True for a completed lock/unlock, the only thing we announce."""
        return self.phase == PHASE_COMPLETED

    @property
    def is_ultra_verification(self) -> bool:
        """Recognize the observed Ultra verification-only record format."""
        body = bytes.fromhex(self.raw)
        return (
            self.phase == PHASE_VERIFIED
            and self.source == "keypad"
            and self.credential in CREDENTIALS.values()
            and self.slot is not None
            and self.keypad_id is not None
            and len(body) >= RECORD_LEN
            and body[7] == 0x00
            and _is_verification_flag(body[9], body[11])
        )

    def as_event_data(self) -> dict[str, Any]:
        """Return the attributes published alongside the fired event."""
        return {
            "source": self.source,
            "credential": self.credential,
            "slot": self.slot,
            "keypad_id": self.keypad_id,
            "timestamp": self.timestamp,
        }


def parse_entry(body: bytes) -> LockLogEntry | None:
    """Decode one log record, or None if it is empty or malformed."""
    if len(body) < RECORD_LEN or not any(body):
        return None

    phase = body[5]
    device = body[6]
    result = body[7]

    if phase == PHASE_DOOR:
        # byte 6 carries the door state on these records, not a source.
        source = "door"
        action = "opened" if device & 0x80 else "closed"
    else:
        source = SOURCES.get(device, f"unknown_0x{device:02x}")
        if (phase == PHASE_VERIFIED and device == 0x0F
                and result == 0x00 and body[9] in CREDENTIALS
                and _is_verification_flag(body[9], body[11])):
            action = "verified"
        else:
            action = EVENT_UNLOCK if result == 0x40 else EVENT_LOCK

    keypad_id = body[8] or None
    cred_code = body[9]
    # A slot is only meaningful when a credential was actually presented.
    credential = CREDENTIALS.get(cred_code) if cred_code else None
    if cred_code and credential is None:
        credential = f"unknown_0x{cred_code:02x}"
    slot = body[10] if cred_code else None

    return LockLogEntry(
        timestamp=int.from_bytes(body[0:4], "big"),
        phase=phase,
        source=source,
        action=action,
        credential=credential,
        slot=slot,
        keypad_id=keypad_id,
        raw=body.hex(),
    )


async def async_read_log(
    device: Any, since: int = 0, limit: int = 20,
    seen_at_since: set[str] | None = None,
) -> list[LockLogEntry]:
    """Read up to ``limit`` records, newest first, stopping at ``since``.

    ``device`` is the live ``SwitchbotLock`` owned by the core switchbot
    integration; reusing it avoids opening a second BLE connection to a lock
    that is already connected.
    """
    LOGGER.debug("LEDGER_TRACE read_start since=%s limit=%s", since, limit)
    result = await device._send_command(CMD_SET_CURSOR + (0).to_bytes(4, "big").hex())  # noqa: SLF001
    if not device._check_command_result(result, 0, RESULT_OK):  # noqa: SLF001
        LOGGER.debug("LEDGER_TRACE read_stop reason=cursor_refused")
        return []

    entries: list[LockLogEntry] = []
    for index in range(limit):
        result = await device._send_command(CMD_READ_ENTRY)  # noqa: SLF001
        if not device._check_command_result(result, 0, RESULT_OK):  # noqa: SLF001
            LOGGER.debug("LEDGER_TRACE read_stop reason=command_refused index=%s", index)
            break
        body = result[1:]
        entry = parse_entry(body)
        if entry is None:
            LOGGER.debug(
                "LEDGER_TRACE read_stop reason=empty_or_malformed index=%s length=%s",
                index, len(body),
            )
            break
        # Only known protocol fields: never print entire records, BLE packets
        # or authentication data. Include records before the watermark check.
        LOGGER.debug(
            "LEDGER_TRACE record index=%s timestamp=%s since=%s length=%s "
            "phase=%s source=%s device=0x%02x result=0x%02x "
            "credential=%s credential_code=0x%02x slot=%s flag=0x%02x "
            "keypad_present=%s action=%s verification=%s completion=%s",
            index, entry.timestamp, since, len(body), entry.phase, entry.source,
            body[6], body[7], entry.credential, body[9], entry.slot, body[11],
            entry.keypad_id is not None, entry.action, entry.is_ultra_verification,
            entry.is_operation,
        )
        if entry.timestamp < since:
            LOGGER.debug("LEDGER_TRACE read_stop reason=older_than_watermark index=%s", index)
            break
        if entry.timestamp == since:
            if seen_at_since is None:
                LOGGER.debug("LEDGER_TRACE read_stop reason=at_watermark index=%s", index)
                break
            if entry.raw in seen_at_since:
                LOGGER.debug("LEDGER_TRACE read_skip reason=already_seen index=%s", index)
                continue
        entries.append(entry)
    else:
        LOGGER.debug("LEDGER_TRACE read_stop reason=limit_reached limit=%s", limit)

    LOGGER.debug("LEDGER_TRACE read_complete accepted=%s", len(entries))
    return entries


def collapse(entries: list[LockLogEntry], window: int = 5) -> list[LockLogEntry]:
    """Reduce the raw records to one entry per real-world operation.

    The lock writes each credential event twice — once when the credential is
    verified and again when the motor finishes — and a hand-turned thumbturn can
    emit three records within two seconds. Keep only completions, then drop
    repeats of the same source and action inside ``window`` seconds.
    """
    kept: list[LockLogEntry] = []
    for entry in sorted(entries, key=lambda e: e.timestamp):
        if not entry.is_operation:
            LOGGER.debug(
                "LEDGER_TRACE collapse_skip reason=non_completion timestamp=%s phase=%s",
                entry.timestamp, entry.phase,
            )
            continue
        if any(
            prev.source == entry.source
            and prev.action == entry.action
            and entry.timestamp - prev.timestamp <= window
            for prev in kept
        ):
            LOGGER.debug(
                "LEDGER_TRACE collapse_skip reason=duplicate timestamp=%s action=%s",
                entry.timestamp, entry.action,
            )
            continue
        kept.append(entry)
    return kept
