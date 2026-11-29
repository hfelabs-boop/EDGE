"""A USB trigger box for tests: a real serial port (a Linux pseudo-terminal) whose 8 output lines follow the bytes
written to it, the way a "byte"-protocol box does (Brain Products TriggerBox, Neurospec, an Arduino sketch).

EDGE's ``ttl_serial`` / ``mindware`` / ``gtec`` trigger output opens ``box.port`` with pyserial exactly as it would
open COM3; each byte written sets the lines to that value until the next byte (EDGE writes the reset code after
``pulse_ms``). The box keeps the history of line states with the time each change arrived (EDGE's master clock),
so a fake amplifier or BioLab can sample the lines like its digital input does (``value_at(t)``).

POSIX only (pseudo-terminals); tests using it skip elsewhere.
"""

from __future__ import annotations

import bisect
import os
import threading
from typing import Any

from edge.clock import now


class TriggerBox:
    def __init__(self, protocol: str = "byte", latency_s: float = 0.0):
        import tty
        self.protocol = protocol
        self.latency = float(latency_s)      # USB transfer delay before the lines change
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.port = os.ttyname(slave)
        self._slave = slave
        self.times: list[float] = [0.0]
        self.values: list[int] = [0]
        self.writes: list[tuple[float, int]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        import select
        buf = b""
        while not self._stop.is_set():
            r, _, _ = select.select([self.master], [], [], 0.05)
            if not r:
                continue
            try:
                data = os.read(self.master, 256)
            except OSError:
                break
            t = now() + self.latency
            if self.protocol == "ascii":
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip().isdigit():
                        self._set(t, int(line.strip()) & 0xFF)
            else:
                for b in data:
                    self._set(t, b)

    def _set(self, t: float, v: int) -> None:
        with self._lock:
            self.writes.append((t, v))
            if v != self.values[-1]:
                self.times.append(t)
                self.values.append(v)

    def value_at(self, t: float) -> int:
        """The line state at master time ``t``."""
        with self._lock:
            i = bisect.bisect_right(self.times, t) - 1
            return self.values[max(0, i)]

    def pulses(self) -> list[dict[str, Any]]:
        """Every non-zero code with when it went on and off (ms)."""
        with self._lock:
            pts = list(zip(self.times, self.values))
        out = []
        for (t, v), nxt in zip(pts, pts[1:] + [(None, None)]):
            if v:
                out.append({"t": t, "code": v, "width_ms": None if nxt[0] is None else (nxt[0] - t) * 1e3})
        return out

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        for fd in (self.master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass


class DigitalInput:
    """What an amplifier's / BioNex's synchronous digital input records: the lines sampled once per sample."""

    def __init__(self, box: TriggerBox | None):
        self.box = box

    def read(self, t_master: float) -> int:
        return self.box.value_at(t_master) if self.box is not None else 0
