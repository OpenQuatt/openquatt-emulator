import io
import socket
import struct
import threading
import unittest

from .cosim import BOILER_RELAY, CosimPeer, fields, MAX_FRAME, read_frame, registration, spi_reply, uint, message
from .memory_comparison import require_match, runtime_fingerprint
from .qualification import qualify
from .run import run


def frame(payload, topic=b"SIM/CLOCK"):
    body = struct.pack("<H", len(topic)) + topic + payload
    return struct.pack("<I", len(body)) + body


class CosimProtocolTest(unittest.TestCase):
    def test_framed_clock_time_and_spi_reply(self):
        packet = read_frame(io.BytesIO(frame(uint(1, 400_000_000) + message(2, b""))))
        self.assertEqual(packet, {1: 400_000_000, 2: b""})
        response = fields(fields(spi_reply(513, b"\xbe\xef"))[8])
        self.assertEqual(response, {1: 513, 2: 1, 3: b"\xbe\xef", 4: 2})

    def test_rejects_truncated_and_oversized_frames(self):
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(frame(uint(1, 2))[:-1]))
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(struct.pack("<I", MAX_FRAME + 1)))
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(frame(b"\x80")))

    def test_disconnect_releases_emulator_with_peer_reader_open(self):
        peer = CosimPeer.__new__(CosimPeer)
        peer.stopping = threading.Event()
        peer.socket, emulator_socket = socket.socketpair()
        with peer.socket, emulator_socket, peer.socket.makefile("rb"):
            emulator_socket.settimeout(1)
            peer.disconnect()
            self.assertTrue(peer.stopping.is_set())
            self.assertEqual(emulator_socket.recv(1), b"")
            peer.disconnect()

    def test_defrost_records_relay_edges_in_guest_time(self):
        plain = fields(fields(fields(registration())[4])[3])[1]
        observed = fields(fields(fields(registration(relay=True))[4])[3])[1]
        self.assertEqual(fields(observed)[2] ^ fields(plain)[2], 1 << BOILER_RELAY)

        peer = CosimPeer.__new__(CosimPeer)
        peer.clock_ms = 0
        peer.opentherm = None
        peer.relay_edges = []
        for usec, pin, level in ((1000, BOILER_RELAY, 1), (2000, BOILER_RELAY, 1),
                                 (3000, 17, 0), (4000, BOILER_RELAY, 0)):
            peer.observe({1: usec * 1000, 3: uint(1, pin) + uint(2, level)})
        self.assertEqual(peer.relay_edges, [{"kind": "r1", "guest_us": 1000, "energized": True},
                                            {"kind": "r1", "guest_us": 4000, "energized": False}])

    def test_unsupported_modes_fail_before_loading_firmware(self):
        invalid = (({"backend": "native"}, "--backend cosim"), ({"mode": "trace"}, "--mode device"),
                   ({"network": "ethernet", "scenario": "pr-memory"}, "pr-memory vereist"),
                   ({"memory_export": "recorder"}, "exportmeting vereist"))
        for options, message in invalid:
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                run(None, **options)

    def test_ntp_fixture_requires_both_a_reply_and_observed_guest_time(self):
        report = {"duration_s": 90, "ntp_fixture": {"epoch": 1768474320}}
        self.assertFalse(qualify(report)[0]["local_ntp"])
        report["local_services"] = {"ntp": 1}
        self.assertFalse(qualify(report)[0]["local_ntp"])
        report["ntp_fixture"]["guest_epoch_ms"] = 1768474364000
        self.assertTrue(qualify(report)[0]["local_ntp"])

    def test_ethernet_memory_comparisons_bind_slirp_and_the_adapter(self):
        sources = dict.fromkeys(("memory.py", "model.py", "network_probe.py", "transport.py",
                                 "cosim.py", "cosim_ethernet.py"), "a" * 64)
        report = {"backend": "cosim", "mode": "device", "network": {"mode": "ethernet"},
                  "fixture_temperature_c": 30, "duration_s": 90, "input": {"chip": "esp32s3"},
                  "executable_sha256": "b" * 64, "odu_library_sha256": "c" * 64,
                  "native_build": {"slirp": "4.7.0"}, "sources": sources}
        original = runtime_fingerprint(report)
        sources["cosim_ethernet.py"] = "d" * 64
        report["native_build"]["slirp"] = "4.9.5"
        with self.assertRaisesRegex(ValueError, "cosim_ethernet.py, slirp"):
            require_match(original, runtime_fingerprint(report))

    def test_retained_web_value_cannot_hide_stale_spi_data(self):
        report = {"duration_s": 90, "backend": "cosim", "pt1000_verified": True, "guest_uptime_ms": 90_000,
                  "cosim": {"registered": True, "spi_replies": 10, "last_spi_reply_ms": 60_000}}
        self.assertFalse(qualify(report)[0]["spi"])
        report["cosim"]["last_spi_reply_ms"] = 89_000
        self.assertTrue(qualify(report)[0]["spi"])
