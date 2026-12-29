"""Optional esp-emu allocation diagnostics around an existing workload."""

import re
import socket
import time

from .atomic import atomic_json


def validate_options(enabled, elf, scenario, reference, without_overlap):
    if enabled != (elf is not None):
        raise ValueError("Gebruik --heap-trace en --elf samen")
    if enabled and (scenario not in ("pr-memory", "mqtt-reconnect", "https")
                    or reference is not None or without_overlap):
        raise ValueError("Heap-tracing vereist pr-memory, mqtt-reconnect of https zonder baseline of negatieve controle")


def control(port, command):
    # A partial line or a lost acknowledgement invalidates the run. Never re-mark.
    with socket.create_connection(("127.0.0.1", port), timeout=2) as connection:
        connection.sendall(f"heap {command}\n".encode("ascii"))
        deadline = time.monotonic() + 2
        reply = bytearray()
        while len(reply) < 128:
            connection.settimeout(max(0, deadline - time.monotonic()))
            chunk = connection.recv(128 - len(reply))
            if not chunk:
                break
            reply.extend(chunk)
            if reply.endswith(b"\n"):
                return reply[:-1].decode("ascii")
    raise ValueError(f"Onvolledig antwoord op heap {command}")


class HeapTrace:
    def __init__(self, port, elf_sha256):
        self.port = port
        self.result = {"elf_sha256": elf_sha256, "complete": False}

    def mark(self, cosim, load_start):
        if "mark_ms" in self.result or cosim.clock_ms < load_start - 10000:
            return
        resets = cosim.resets
        live = re.fullmatch(r"ok live=([1-9][0-9]*) blocks=([1-9][0-9]*)", control(self.port, "report"))
        if not live:
            raise ValueError("Geen actieve heap-tracing aangetoond")
        if control(self.port, "mark") != "ok" or cosim.clock_ms >= load_start or resets != cosim.resets:
            raise ValueError("Geen bevestigde heap mark vóór de belasting")
        self.result.update(mark_ms=cosim.clock_ms, resets_at_mark=resets,
                           live_bytes_before=int(live[1]), live_blocks_before=int(live[2]))

    def diff(self, cosim):
        if "diff_ms" in self.result:
            return
        if "mark_ms" not in self.result or cosim.resets != self.result["resets_at_mark"]:
            raise ValueError("Geen geldige heap mark binnen dezelfde boot")
        reply = re.fullmatch(r"ok leaked=([0-9]+) blocks=([0-9]+)", control(self.port, "diff"))
        if not reply or cosim.resets != self.result["resets_at_mark"]:
            raise ValueError("Geen geldige heap diff binnen dezelfde boot")
        self.result.update(diff_ms=cosim.clock_ms, retained_bytes=int(reply[1]), retained_blocks=int(reply[2]))

    def finish(self, out, elf_unchanged):
        result = self.result
        result["elf_unchanged"] = elf_unchanged
        if elf_unchanged and "diff_ms" in result:
            # Keep only the marked interval, not all live allocations at shutdown.
            lines = (out / "serial.log").read_text().splitlines()
            headers = [i for i, line in enumerate(lines) if line.startswith("Heap diff:")]
            if len(headers) == 1:
                table = lines[headers[0]:]
                expected = f"Heap diff: {result['retained_blocks']} blocks live, {result['retained_bytes']} bytes since the mark"
                if (table[0] == expected and len(table) >= 2 and "ALLOCATED AT" in table[1]):
                    rows = []
                    for line in table[2:]:
                        if not re.match(r"^\s+(?:\d+\s+\d+\s+\S|\.\.\. \d+ more places)", line):
                            break
                        rows.append(line)
                    if rows or not result["retained_blocks"]:
                        result.update(complete=True, allocation_sites=rows)
        atomic_json(out / "heap-trace.json", result)
