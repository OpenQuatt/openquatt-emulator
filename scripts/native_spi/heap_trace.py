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


def allocation_table(lines, size, blocks):
    headers = [i for i, line in enumerate(lines) if line.startswith("Heap diff:")]
    if len(headers) != 1:
        return None
    table = lines[headers[0]:]
    if (len(table) < 2 or table[0] != f"Heap diff: {blocks} blocks live, {size} bytes since the mark"
            or table[1].split() != ["BYTES", "BLOCKS", "ALLOCATED", "AT"]):
        return None
    sites = []
    for line in table[2:]:
        # esp-emu lists the largest sites and explicitly counts any omitted ones.
        if omitted := re.fullmatch(r"\s+\.\.\. ([1-9][0-9]*) more places", line):
            count = int(omitted[1])
            if len(sites) < 15 or blocks < count or size < 0:
                return None
            return {"allocation_sites": sites, "omitted_sites": count}
        row = re.fullmatch(r"\s+([0-9]+)\s+([1-9][0-9]*)\s+(\S.*)", line)
        if not row:
            break
        size -= int(row[1])
        blocks -= int(row[2])
        sites.append({"bytes": int(row[1]), "blocks": int(row[2]), "location": row[3]})
    if size == blocks == 0:
        return {"allocation_sites": sites, "omitted_sites": 0}
    return None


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

    def finish(self, out, elf_unchanged, resets):
        result = self.result
        result["elf_unchanged"] = elf_unchanged
        if elf_unchanged and "diff_ms" in result and resets == result["resets_at_mark"]:
            # Keep only the marked interval, not all live allocations at shutdown.
            lines = (out / "serial.log").read_text().splitlines()
            table = allocation_table(lines, result["retained_bytes"], result["retained_blocks"])
            if table is not None:
                result.update(complete=True, **table)
        atomic_json(out / "heap-trace.json", result)
