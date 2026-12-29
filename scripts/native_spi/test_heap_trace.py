"""Check the evidence boundary for optional allocation tracing."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import heap_trace, run
from .qualification import qualify
from .test_tooling import merged


class TraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        self.trace = heap_trace.HeapTrace(19004, "a" * 64)
        self.guest = SimpleNamespace(clock_ms=110000, resets=0)
        self.control = self.enterContext(patch.object(heap_trace, "control"))
        self.control.side_effect = ["ok live=2000 blocks=50", "ok", "ok leaked=24 blocks=2"]

    def test_requires_matching_elf_and_separate_run(self):
        binary = self.out / "firmware.factory.bin"
        binary.write_bytes(merged())
        for options in ({"heap_trace": True}, {"elf": binary}, {"heap_trace": True, "elf": binary},
                        {"heap_trace": True, "elf": binary, "memory_reference": {}},
                        {"heap_trace": True, "elf": binary, "without_overlap": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                run.run(binary, seconds=240, scenario="pr-memory", **options)
        with self.assertRaisesRegex(ValueError, "Heap-tracing"):
            run.run(binary, heap_trace=True, elf=binary)

    def test_control_port_follows_mqtt_and_api(self):
        elf = self.out / "firmware.elf"
        elf.write_bytes(b"ELF")
        with patch.object(run, "factory_info", return_value={"elf_sha256": run.sha(elf)}), \
                patch.object(run, "reserve_ports"), patch.object(run, "run_owned") as launch, \
                patch("scripts.native_spi.ha_mqtt_probe.api_dependencies"):
            for scenario, network, ha_api, port in (("pr-memory", "wifi", False, 19804),
                                                    ("mqtt-reconnect", "ethernet", False, 19805),
                                                    ("mqtt-reconnect", "ethernet", True, 19806)):
                run.run(elf, seconds=420, network=network, scenario=scenario, base=19800,
                        ha_api=ha_api, heap_trace=True, elf=elf)
                ports = launch.call_args.args[3]
                self.assertEqual(ports["control"], port)
                self.assertEqual(len(ports), len(set(ports.values())))
            with self.assertRaisesRegex(ValueError, "65535"):
                run.run(elf, seconds=240, scenario="pr-memory", base=65532, heap_trace=True, elf=elf)

    def test_measures_once_and_only_saves_marked_allocations(self):
        self.guest.clock_ms = 90000
        self.trace.mark(self.guest, 120000)
        self.control.assert_not_called()
        self.guest.clock_ms = 110000
        for _ in range(2):
            self.trace.mark(self.guest, 120000)
        self.guest.clock_ms = 210000
        for _ in range(2):
            self.trace.diff(self.guest)
        self.assertEqual([call.args[1] for call in self.control.call_args_list], ["report", "mark", "diff"])
        (self.out / "serial.log").write_text(
            "Heap report: 50 blocks live, 2000 bytes\nHeap diff: 2 blocks live, 24 bytes since the mark\n"
            "     BYTES   BLOCKS  ALLOCATED AT\n       24   2  alloc (web.cpp:1)\nHeap trace: other\n")
        self.trace.finish(self.out, True, 0)
        result = json.loads((self.out / "heap-trace.json").read_text())
        self.assertTrue(result["complete"])
        self.assertEqual(result["retained_bytes"], 24)
        self.assertEqual(result["allocation_sites"], [{"bytes": 24, "blocks": 2, "location": "alloc (web.cpp:1)"}])

    def test_partial_or_mixed_tables_are_incomplete(self):
        lines = ["Heap diff: 2 blocks live, 24 bytes since the mark", " BYTES BLOCKS ALLOCATED AT", " 12 1 alloc"]
        for tail in ([], ["uart", " 12 1 alloc"], [" 11 1 alloc"], [" 12 2 alloc"], [" ... 2 more places"]):
            with self.subTest(tail=tail):
                self.assertIsNone(heap_trace.allocation_table(lines + tail, 24, 2))
        self.assertIsNone(heap_trace.allocation_table(lines + [" ... 1 more places"], 24, 2))
        lines[0] = "Heap diff: 17 blocks live, 204 bytes since the mark"
        table = heap_trace.allocation_table(lines + [" 12 1 alloc"] * 14 + [" ... 2 more places"], 204, 17)
        self.assertEqual(table["omitted_sites"], 2)

    def test_missing_ack_inactive_trace_and_late_mark_fail(self):
        for replies in (["ok live=0 blocks=0"], ["ok live=10 blocks=1", "error"]):
            self.control.side_effect = replies
            with self.assertRaises(ValueError):
                self.trace.mark(self.guest, 120000)
            self.assertNotIn("mark_ms", self.trace.result)
        self.control.side_effect = ["ok live=1 blocks=1", "ok"]
        with self.assertRaises(ValueError):
            self.trace.mark(self.guest, self.guest.clock_ms)

    def test_reset_or_missing_table_cannot_qualify(self):
        self.trace.mark(self.guest, 120000)
        self.guest.resets += 1
        with self.assertRaises(ValueError):
            self.trace.diff(self.guest)
        self.assertFalse(qualify({"duration_s": 1, "heap_trace": self.trace.result})[0]["heap_trace"])

    def test_lost_diff_response_or_changed_elf_is_not_a_zero_measurement(self):
        self.trace.mark(self.guest, 120000)
        self.control.side_effect = ["ok", "ok leaked=0 blocks=0"]
        with self.assertRaises(ValueError):
            self.trace.diff(self.guest)
        self.assertNotIn("retained_bytes", self.trace.result)
        self.trace.diff(self.guest)
        (self.out / "serial.log").write_text("Heap diff: 0 blocks live, 0 bytes since the mark\n   BYTES BLOCKS ALLOCATED AT\n")
        self.trace.finish(self.out, False, 0)
        self.assertFalse(self.trace.result["complete"])
        self.assertFalse(json.loads((self.out / "heap-trace.json").read_text())["elf_unchanged"])
        self.trace.finish(self.out, True, 1)
        self.assertFalse(self.trace.result["complete"])
        self.trace.finish(self.out, True, 0)
        self.assertTrue(self.trace.result["complete"])
