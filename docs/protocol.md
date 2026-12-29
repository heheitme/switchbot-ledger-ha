# The lock log protocol

Documented here because it is not documented anywhere else.

SwitchBot locks keep an event log on the device — the same log the SwitchBot app
shows under *Logs*. It is readable over the lock's normal encrypted BLE channel,
using the key the Home Assistant `switchbot` integration already holds. No cloud
call, no pairing change.

## Commands

```
57 00 14 01 <4-byte base timestamp>   set the read cursor (0 = start from newest)
57 00 14 05                           read the next entry; repeat until empty
```

The lock answers `01` normally and `06` on success-but-low-battery. A record of
all zero bytes means the end of the log.

`SwitchbotLock._send_command()` in the stock PySwitchbot library already handles
the encryption, so `result[1:]` is the plaintext record.

## Record layout

Fourteen bytes:

```
TS(4, big-endian, UTC) | 00 | phase | device | result | keypad | type | slot | flag | 00 00
```

### phase — byte 5

| value | meaning |
|---|---|
| `1` | operation completed |
| `2` | credential verified |
| `3` | door sensor |

**On the originally tested firmware, phases 2 and 1 are the same operation recorded twice**, roughly four seconds
apart, with identical device and payload. Treating them as separate events
double-counts every keypad unlock. Phase 1 remains the preferred completion record.

On another Lock Ultra firmware version (2.1), successful keypad unlocks were
observed to produce only phase 2 records, with result `0x00`, a known
credential type and flag `0x01`. Both PIN and fingerprint records exhibited
this pattern. The flag alone is insufficient to prove the motor completed.
For this format on Lock Ultra, Ledger correlates a newly read verification
with a recent BLE motor-state transition from locked or unlocking to unlocked.
It uses a 15-second receipt-time window because the lock's clock may drift.
Ambiguous credentials, a blocked motor, stale records and initial unlocked
state do not result in an inferred unlock. Native completion records take
precedence when present. A matching delayed native completion is deduplicated
within the same unlock cycle. This is a best-effort inference; closely spaced
unrelated operations may be ambiguous, and firmware with a different format
may require further testing.

### device — byte 6

On phases 1 and 2, what performed the operation:

| value | meaning |
|---|---|
| `0x00` | remote command — app, Home Assistant, Apple Home |
| `0x0f` | keypad |
| `0x10` | mechanical — physical key or inside thumbturn |
| `0x16` | the lock's own button |

On phase 3 this byte is the door state instead: `0x80` opened, `0x00` closed.

### result — byte 7

`0x40` unlock, `0x00` lock.

### payload — bytes 8 onward

| byte | meaning |
|---|---|
| `keypad` | identifies which keypad reported the credential; zero on non-keypad records |
| `type` | `0x01` PIN, `0x02` NFC, `0x03` fingerprint, `0x00` none |
| `slot` | credential index, matching the order credentials were added in the app |
| `flag` | `0x01` on PIN records and observed Ultra fingerprint verification records — meaning not independently established |

## What the log does not contain

Each of these was tested, not assumed:

- **Rejected credentials.** Two deliberately wrong PINs, entered until the lock
  refused them, produced no records at all. Failed attempts never reach the log.
- **Auto-lock.** It writes no phase-1 record. The door closing is the only
  trace, so auto-lock can only be inferred from a lock state that changed with
  no operation record to explain it.
- **Which side moved the mechanism.** A physical key from outside and the inside
  thumbturn both report `0x10`. The lock senses the mechanism turning and cannot
  tell which side turned it.
- **Paired accessories.** Neither of the lock's two documented read commands
  (`57 0f 4f 81 xx` lock info, `57 02` basic settings) contains the keypad id
  that appears in log records, so a keypad cannot be matched to its lock without
  asking the user.

## Practical notes

- Mechanical operations are noisy. A single thumbturn turn emitted three records
  within two seconds. Collapse records by source and action inside a short
  window.
- Timestamps come from the lock's own clock and are UTC.
- Records are returned newest first.
- The lock's advertisement carries a counter at `manufacturer_data[6]` which
  increments on every recorded event. Watching it is a better read trigger than
  lock entity state, because it also fires for operations that leave the state
  unchanged — locking an already-locked door, for instance. It also moves while
  a BLE client is connected, so moves seen during a connection are not events.
