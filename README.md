# SwitchBot Ledger

[![hacs][hacs-badge]][hacs]

A companion to Home Assistant's **SwitchBot Bluetooth** integration that reports
**how** your lock was operated — keypad, the lock's button, by hand, or a remote
command — by reading the event log stored on the lock itself. Also exposes the
battery level of a SwitchBot keypad.

Entirely local. It does not replace, patch or fork the core integration, and
declares no Python requirements of its own.

## Requirements

- The core **SwitchBot Bluetooth** integration, already set up with your lock.
- A Bluetooth adapter or ESPHome Bluetooth proxy in range of the lock.
- For keypad battery, a receiver in range of the keypad as well.

## Installation

### HACS

1. HACS → **⋮** → **Custom repositories**
2. Add `https://github.com/marl1w/switchbot-ledger-ha`, category **Integration**
3. Install **SwitchBot Ledger**, then restart Home Assistant

### Manual

Copy `custom_components/switchbot_ledger` into your `config/custom_components`
directory and restart Home Assistant.

## Setup

**Settings → Devices & Services → Add Integration → SwitchBot Ledger**

Pick the lock you want to extend, then the keypad on that door if one is in
range. Repeat once per lock.

The keypad can be chosen or changed later from the integration's **Configure**
button — useful if the keypad was out of Bluetooth range at setup time.

Each lock gets one device of its own, holding every entity below. Nothing is
added to the device the core SwitchBot integration created, so changes on that
side cannot disturb these entities.

## What you get

An **Operation** event entity, firing `lock` and `unlock` with these
attributes:

| attribute | values |
|---|---|
| `source` | `keypad`, `lock_button`, `manual`, `remote`, `unknown_0x??` |
| `credential` | `pin`, `nfc`, `fingerprint`, or `null` |
| `slot` | credential index, as ordered in the SwitchBot app |
| `keypad_id` | identifies the keypad, when more than one is paired |
| `timestamp` | the lock's own timestamp for the event (UTC) |

Sensors for the most recent operation, so it can be shown on a dashboard
without writing a template:

| entity | example |
|---|---|
| Last operation | `unlock` |
| Last operation source | `keypad` |
| Last operation credential | `fingerprint` |
| Last operation slot | `12` |
| Last operation time | timestamp |

Plus a **Keypad battery** sensor for the selected keypad.

```yaml
automation:
  - triggers:
      - trigger: state
        entity_id: event.front_door_operation
    conditions:
      - condition: template
        value_template: "{{ trigger.to_state.attributes.source == 'keypad' }}"
    actions:
      - action: notify.mobile_app
        data:
          message: >
            Front door unlocked with
            {{ trigger.to_state.attributes.credential }}
```

## Supported models

Developed and verified against the **Lock Ultra**. Lock, Lock Lite, Lock Pro,
Lock Pro Wi-Fi, Lock Vision and Lock Vision Pro are accepted but untested — an
unrecognised value is reported as `unknown_0x??` rather than mislabelled.

## Known limits

Rejected credentials and auto-lock are not written to the lock's log, and a
physical key cannot be told apart from the inside thumbturn. These are
properties of the lock, not of this integration —
see [docs/protocol.md](docs/protocol.md).

## Documentation

- [The lock log protocol](docs/protocol.md)
- [How this was decoded](docs/findings.md)

## License

MIT

[hacs]: https://github.com/hacs/integration
[hacs-badge]: https://img.shields.io/badge/HACS-Custom-41BDF5.svg


### Lock Ultra verification-only firmware

For a Lock Ultra that records keypad verification without a completion record,
Ledger can infer an unlock when a fresh, recognized verification coincides
with an observed BLE transition to unlocked. This preserves the credential
type and slot. Fingerprint verification records with flags `0x00` and
`0x01` are both recognized, but neither flag alone confirms an unlock.
Existing completion records remain preferred. The fallback
is conservative and may omit events when evidence is missing or ambiguous;
it is not suitable as the sole evidence for security-critical automations.

Run the synthetic regression tests with:

```sh
python -m unittest discover -s tests -v
```

### Troubleshooting missing unlock events

Diagnostic logging uses the standard Home Assistant DEBUG level and is
inactive at normal INFO/WARNING levels. It adds no separate log file or BLE
traffic. To troubleshoot, enable debug logging only for
`custom_components.switchbot_ledger`. The
`LEDGER_TRACE` messages show the motor state, history cursor and decoded
record fields, candidate selection, correlation outcome and event publication.
They are intended for comparing successful and missing operations without
logging raw BLE packets, command responses or authentication material.
Credential types, slot indexes and timestamps are still private access
history; review logs before sharing them.

In Developer tools → Actions, run:

```yaml
action: logger.set_level
data:
  custom_components.switchbot_ledger: debug
```

Lock the door, wait for the lock event, then unlock with one credential.
Leave the door unlocked for at least 30 seconds and repeat with a known
working credential. Filter the Home Assistant logs for `LEDGER_TRACE`.
For Home Assistant Container, for example (replace the container name if
needed):

```sh
docker logs -f --since 1m homeassistant 2>&1 | grep --line-buffered -F LEDGER_TRACE
```

Stop the capture with Ctrl+C, then restore the usual logging level in
Developer tools → Actions (use your previous level if different):

```yaml
action: logger.set_level
data:
  custom_components.switchbot_ledger: warning
```

Stopping the log capture does not disable debug logging. Debug logging can
increase log storage usage while enabled; configure Docker log rotation if
using Home Assistant Container. Review diagnostic output before sharing it,
and do not publish personal credential mappings or access history.
