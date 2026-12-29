"""Regression tests using synthetic records and a fake BLE transport."""

import importlib
from pathlib import Path
import sys
import types
from unittest.mock import patch
import unittest

# Load the pure protocol modules without importing Home Assistant's setup.
PACKAGE = "_ledger_test"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] /
                        "custom_components" / "switchbot_ledger")]
sys.modules[PACKAGE] = package
log = importlib.import_module(f"{PACKAGE}.lock_log")
correlation = importlib.import_module(f"{PACKAGE}.correlation")


def record(timestamp=100, phase=2, result=0, credential=1, slot=4, flag=1,
           source=0x0F, keypad=7):
    """Build a synthetic record, with no household identifiers."""
    return timestamp.to_bytes(4, "big") + bytes(
        [0, phase, source, result, keypad, credential, slot, flag, 0, 0]
    )


def entry(**kwargs):
    return log.parse_entry(record(**kwargs))


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self.tracker = correlation.UltraUnlockCorrelation()
        self.tracker.observe(correlation.LOCKED, 0)

    def test_pin_before_motor_finishes(self):
        self.tracker.observe(correlation.UNLOCKING, 1)
        self.tracker.ingest([entry()], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))
        self.tracker.observe(correlation.UNLOCKED, 3)
        event = self.tracker.confirmed_unlock(3)
        self.assertEqual(event.action, "unlock")
        self.assertEqual(event.credential, "pin")
        self.assertEqual(event.slot, 4)
        self.assertEqual(event.timestamp, 100)
        self.assertIsNone(self.tracker.confirmed_unlock(4))

    def test_fingerprint_after_motor_finishes(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry(credential=3, slot=5)], 3)
        event = self.tracker.confirmed_unlock(3)
        self.assertEqual((event.credential, event.slot, event.keypad_id),
                         ("fingerprint", 5, 7))

    def test_fingerprint_zero_flag_before_motor_finishes(self):
        candidate = entry(credential=3, flag=0)
        self.assertEqual(candidate.action, "verified")
        self.assertTrue(candidate.is_ultra_verification)
        self.assertFalse(candidate.is_operation)
        self.assertEqual(log.collapse([candidate]), [])
        self.tracker.observe(correlation.UNLOCKING, 1)
        self.tracker.ingest([candidate], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))
        self.tracker.observe(correlation.UNLOCKED, 3)
        event = self.tracker.confirmed_unlock(3)
        self.assertEqual(event.action, "unlock")
        self.assertEqual((event.credential, event.slot), ("fingerprint", 4))
        self.assertIsNone(self.tracker.confirmed_unlock(4))

    def test_fingerprint_zero_flag_after_motor_finishes(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        candidate = entry(credential=3, flag=0)
        self.tracker.ingest([candidate], 3)
        event = self.tracker.confirmed_unlock(3)
        self.assertEqual(event.as_event_data(), candidate.as_event_data())
        self.assertEqual(event.action, "unlock")

    def test_fingerprint_zero_flag_without_physical_transition(self):
        self.tracker.ingest([entry(credential=3, flag=0)], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_fingerprint_mixed_flags_ambiguous(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry(credential=3, flag=0),
                             entry(credential=3, flag=1, slot=6)], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_verification_flag_scope(self):
        for credential, flag, recognized in [
            (1, 0, False), (1, 1, True),
            (2, 0, False), (2, 1, True),
            (3, 0, True), (3, 1, True), (3, 2, False),
            (3, 255, False), (8, 0, False), (8, 1, False),
        ]:
            with self.subTest(credential=credential, flag=flag):
                candidate = entry(credential=credential, flag=flag)
                self.assertEqual(candidate.is_ultra_verification, recognized)
                self.assertEqual(candidate.action == "verified", recognized)

    def test_zero_flag_other_invalid_fields_not_promoted(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        for fields in [{"source": 0}, {"result": 0x40},
                       {"keypad": 0}, {"phase": 3}]:
            with self.subTest(fields=fields):
                candidate = entry(credential=3, flag=0, **fields)
                self.assertFalse(candidate.is_ultra_verification)
                self.tracker.ingest([candidate], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_jam_and_unrelated_later_unlock(self):
        self.tracker.observe(correlation.UNLOCKING, 1)
        self.tracker.ingest([entry()], 2)
        self.tracker.observe(5, 3)  # unlocking blocked
        self.assertIsNone(self.tracker.confirmed_unlock(4))
        self.tracker.observe(correlation.LOCKED, 5)
        self.tracker.observe(correlation.UNLOCKED, 6)
        self.assertIsNone(self.tracker.confirmed_unlock(6))

    def test_initially_unlocked_and_stale_record(self):
        tracker = correlation.UltraUnlockCorrelation()
        tracker.observe(correlation.UNLOCKED, 1)
        tracker.ingest([entry()], 2)
        self.assertIsNone(tracker.confirmed_unlock(2))

    def test_expired_verification(self):
        self.tracker.observe(correlation.UNLOCKING, 1)
        self.tracker.ingest([entry()], 2)
        self.tracker.observe(correlation.UNLOCKED, 30)
        self.assertIsNone(self.tracker.confirmed_unlock(30))

    def test_ambiguous_credentials(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry(), entry(slot=6)], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_repeated_reads_do_not_duplicate(self):
        self.tracker.observe(correlation.UNLOCKING, 1)
        self.tracker.ingest([entry(), entry()], 2)
        self.tracker.observe(correlation.UNLOCKED, 3)
        self.assertIsNotNone(self.tracker.confirmed_unlock(3))
        self.tracker.ingest([entry()], 4)
        self.assertIsNone(self.tracker.confirmed_unlock(4))

    def test_native_completion_precedes_fallback(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry()], 2)
        self.assertTrue(self.tracker.accept_native(entry(phase=1, result=0x40)))
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_native_other_source_blocks_attribution(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry()], 2)
        self.assertTrue(self.tracker.accept_native(
            entry(phase=1, result=0x40, source=0, keypad=0, credential=0)))
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_delayed_native_completion_deduplicated(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        self.tracker.ingest([entry()], 2)
        self.assertIsNotNone(self.tracker.confirmed_unlock(2))
        self.assertFalse(self.tracker.accept_native(
            entry(timestamp=104, phase=1, result=0x40)))
        self.assertTrue(self.tracker.accept_native(
            entry(timestamp=105, phase=1, result=0x40, slot=9)))

    def test_new_cycle_reuses_same_slot(self):
        for now, timestamp in [(1, 100), (5, 104)]:
            self.tracker.observe(correlation.UNLOCKED, now)
            self.tracker.ingest([entry(timestamp=timestamp)], now)
            self.assertIsNotNone(self.tracker.confirmed_unlock(now))
            self.tracker.observe(correlation.LOCKED, now + 1)

    def test_unrecognized_records_not_promoted(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        for candidate in [entry(flag=0), entry(credential=8),
                          entry(source=0), entry(result=0x40)]:
            self.tracker.ingest([candidate], 2)
        self.assertIsNone(self.tracker.confirmed_unlock(2))

    def test_legacy_completion_and_collapse(self):
        locked = entry(phase=1, credential=0, flag=0)
        unlocked = entry(timestamp=105, phase=1, result=0x40)
        self.assertEqual(locked.action, "lock")
        self.assertEqual(unlocked.action, "unlock")
        self.assertEqual(log.collapse([locked, unlocked, entry()]),
                         [locked, unlocked])

    def test_trace_reports_rejected_verification(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        with self.assertLogs(log.LOGGER, level="DEBUG") as captured:
            self.tracker.ingest([entry(flag=2, credential=3)], 2)
            self.assertIsNone(self.tracker.confirmed_unlock(2))
        trace = "\n".join(captured.output)
        self.assertIn("reason=unrecognized_verification", trace)
        self.assertIn("reason=no_unique_candidate", trace)

    def test_trace_reports_ambiguity_and_timeout(self):
        self.tracker.observe(correlation.UNLOCKED, 1)
        with self.assertLogs(log.LOGGER, level="DEBUG") as captured:
            self.tracker.ingest([entry(), entry(slot=6)], 2)
            self.assertIsNone(self.tracker.confirmed_unlock(2))
            self.assertIsNone(self.tracker.confirmed_unlock(20))
        trace = "\n".join(captured.output)
        self.assertIn("reason=ambiguous", trace)
        self.assertIn("reason=confirmation_timeout", trace)

    def test_ultra_advertisement_status(self):
        for status in range(6):
            data = bytes(7) + bytes([0x82 | (status << 3)]) + bytes(4)
            self.assertEqual(correlation.ultra_status(data), status)
        self.assertIsNone(correlation.ultra_status(bytes(8)))


class FakeDevice:
    def __init__(self, records):
        self.records = iter(records)

    async def _send_command(self, command):
        if command.startswith(log.CMD_SET_CURSOR):
            return b"\x01"
        return b"\x01" + next(self.records, bytes(14))

    def _check_command_result(self, result, index, allowed):
        return result[index] in allowed


class LogReadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_second_new_completion_is_not_skipped(self):
        verified = entry()
        completed = entry(phase=1, result=0x40)
        device = FakeDevice([record(), record(phase=1, result=0x40),
                             record(timestamp=99)])
        records = await log.async_read_log(
            device, since=100, seen_at_since={verified.raw}
        )
        self.assertEqual(records, [completed])


    async def test_trace_reports_record_before_watermark_without_raw_bytes(self):
        synthetic = record(timestamp=99, credential=3, flag=0)
        # Unknown trailing bytes must never be logged as raw data.
        synthetic = synthetic[:-2] + bytes.fromhex("cafe")
        with self.assertLogs(log.LOGGER, level="DEBUG") as captured:
            entries = await log.async_read_log(FakeDevice([synthetic]), since=100)
        self.assertEqual(entries, [])
        trace = "\n".join(captured.output)
        self.assertIn("credential=fingerprint", trace)
        self.assertIn("flag=0x00", trace)
        self.assertIn("verification=True", trace)
        self.assertIn("reason=older_than_watermark", trace)
        self.assertNotIn(synthetic.hex(), trace)
        self.assertNotIn("cafe", trace)


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_verification_then_unlocked_emits_from_watcher(self):
        for credential, flag in [(1, 1), (3, 0), (3, 1)]:
            with self.subTest(credential=credential, flag=flag):
                await self._check_watcher(credential, flag)

    async def _check_watcher(self, credential, flag):
        # Minimal HA import stubs; the watcher itself runs with its real
        # async reader, timestamp watermark and event fan-out.
        from types import SimpleNamespace
        import asyncio

        modules = {
            "homeassistant": types.ModuleType("homeassistant"),
            "homeassistant.components": SimpleNamespace(bluetooth=SimpleNamespace()),
            "homeassistant.config_entries": SimpleNamespace(ConfigEntry=object),
            "homeassistant.core": SimpleNamespace(HomeAssistant=object,
                                                  callback=lambda fn: fn),
        }
        with patch.dict(sys.modules, modules):
            watcher_module = importlib.import_module(f"{PACKAGE}.watcher")
        device = FakeDevice([record(timestamp=90, phase=1, credential=0, flag=0)])
        config = SimpleNamespace(
            data={"address": "synthetic", "sensor_type": "lock_ultra"},
            title="Test lock",
            runtime_data=SimpleNamespace(device=device),
        )
        watcher = watcher_module.LockLogWatcher(
            SimpleNamespace(loop=asyncio.get_running_loop()), config
        )
        events = []
        watcher.add_listener(events.append)
        self.assertTrue(await watcher._async_read(announce=False))
        self.assertEqual(events, [])
        tracker = watcher._correlation
        now = watcher.hass.loop.time()
        tracker.observe(correlation.LOCKED, now)
        tracker.observe(correlation.UNLOCKING, now + 0.01)
        device.records = iter([
            record(credential=credential, flag=flag),
            record(timestamp=90, phase=1, credential=0, flag=0),
        ])
        self.assertTrue(await watcher._async_read())
        self.assertEqual(events, [])
        tracker.observe(correlation.UNLOCKED, watcher.hass.loop.time())
        device.records = iter([
            record(credential=credential, flag=flag),
            record(timestamp=90, phase=1, credential=0, flag=0),
        ])
        self.assertTrue(await watcher._async_read())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].action, "unlock")
        self.assertEqual(events[0].slot, 4)
        self.assertEqual(events[0].credential, log.CREDENTIALS[credential])
        device.records = iter([record(credential=credential, flag=flag)])
        self.assertFalse(await watcher._async_read())
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
