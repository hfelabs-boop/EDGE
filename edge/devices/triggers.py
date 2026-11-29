"""TTL trigger outputs: serial/USB trigger boxes and parallel ports.

These are what you wire into the trigger/event input of an EEG amplifier,
physiology system (MindWare, BIOPAC), fNIRS, MRI scanner log, or eye tracker.
Each marker's ``code`` (1-255) is written as a pulse of ``pulse_ms``.

Supported protocols:
  * ``byte``    - write the code as one byte, then the reset code after the pulse
                  (Brain Products TriggerBox, Neurospec, Arduino/Teensy sketches, BIOPAC STP via USB-TTL)
  * ``cedrus``  - Cedrus StimTracker / c-pod "mh" command
  * ``ascii``   - write the code as text followed by newline (custom microcontrollers)
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

from ..events import Marker
from . import register
from .base import Device, DeviceError


class _Pulser:
    """Writes a code, then resets after ``pulse_ms`` without blocking the frame loop.

    A code that comes while the previous pulse is still on is a *collision*: the receiver would see the second code
    straight after the first (and nothing at all if both are the same code, or if they are closer than one of its
    samples). With ``gap_ms`` > 0 such codes are queued: the current pulse is cut short once it has been on for
    ``gap_ms``, the lines are reset for ``gap_ms``, then the next code goes on, so the receiver logs every event, each
    a little late; ``collisions`` and ``delayed_ms`` say how often and by how much. Without a gap the new code is
    written at once (the previous behaviour)."""

    def __init__(self, write, pulse_ms: float, reset_code: int, gap_ms: float = 0.0):
        self.write = write
        self.pulse = pulse_ms / 1000.0
        self.reset = reset_code
        self.gap = max(0.0, float(gap_ms or 0.0)) / 1000.0
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._queue: list[tuple[int, float]] = []
        self._phase = "idle"          # idle | on | gap
        self._on_t = 0.0
        self._cut = False
        self.collisions = 0
        self.delayed_ms: list[float] = []
        self.sent = 0

    def _later(self, seconds: float, fn, *args) -> None:
        self._timer = threading.Timer(max(0.0, seconds), fn, args=args)
        self._timer.daemon = True
        self._timer.start()

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def send(self, code: int) -> None:
        with self._lock:
            self.sent += 1
            if self._phase == "idle":
                self._on(code)
                return
            self.collisions += 1
            if self.gap <= 0:
                self._cancel()
                self._on(code)
                return
            self._queue.append((code, time.perf_counter()))
            if self._phase == "on" and not self._cut:        # cut the current pulse short (after gap_ms on)
                self._cancel()
                self._cut = True
                self._later(self.gap - (time.perf_counter() - self._on_t), self._off_then_next)

    def _on(self, code: int) -> None:
        self.write(code)
        self._phase, self._on_t, self._cut = "on", time.perf_counter(), False
        if self._queue:
            self._cut = True
            self._later(self.gap, self._off_then_next)
        elif self.pulse > 0:
            self._later(self.pulse, self._reset)
        else:
            self._phase, self._timer = "idle", None       # pulse 0: the lines stay set

    def _off_then_next(self) -> None:
        with self._lock:
            self.write(self.reset)
            self._phase = "gap"
            self._later(self.gap, self._next)

    def _next(self) -> None:
        with self._lock:
            if not self._queue:
                self._phase, self._timer = "idle", None
                return
            code, t_req = self._queue.pop(0)
            self.delayed_ms.append((time.perf_counter() - t_req) * 1000.0)
            self._on(code)

    def _reset(self) -> None:
        with self._lock:
            self.write(self.reset)
            self._phase, self._timer = "idle", None


@register
class SerialTrigger(Device):
    type_name = "ttl_serial"
    description = "TTL triggers via a serial/USB trigger box (Brain Products TriggerBox, Cedrus, Arduino, ...)."
    capabilities = {"markers", "ttl"}
    requires = ["serial"]
    options_schema = {
        "port": {"type": "str", "default": "", "help": "COM3, /dev/ttyACM0 ... (empty = auto when only one port)"},
        "baudrate": {"type": "int", "default": 115200},
        "protocol": {"type": "choice", "choices": ["byte", "cedrus", "ascii"], "default": "byte"},
        "pulse_ms": {"type": "float", "default": 10.0, "help": "pulse width; 0 = leave lines set"},
        "reset_code": {"type": "int", "default": 0},
        "code_map": {"type": "dict", "default": {}, "help": "label -> code mapping for markers without a code"},
        "gap_ms": {"type": "float", "default": 0.0,
                   "help": "a marker that comes while the previous pulse is still on: reset the lines for this long "
                           "first, so the recorder sees two events (0 = write it at once)"},
    }

    def connect(self) -> None:
        try:
            import serial  # pyserial
            from serial.tools import list_ports
        except ImportError as e:
            raise DeviceError("pyserial is required: pip install pyserial") from e
        port = self.options["port"]
        if not port:
            ports = list(list_ports.comports())
            if len(ports) != 1:
                raise DeviceError(f"set 'port' explicitly; found: {[p.device for p in ports]}")
            port = ports[0].device
        self.ser = serial.Serial(port, int(self.options["baudrate"]), timeout=0, write_timeout=0.05)
        from .inputs import low_latency
        low_latency(self.ser)
        self.port = port
        proto = self.options["protocol"]

        def write(code: int) -> None:
            if proto == "cedrus":
                self.ser.write(b"mh" + bytes([code & 0xFF, 0]))
            elif proto == "ascii":
                self.ser.write(f"{code}\n".encode())
            else:
                self.ser.write(bytes([code & 0xFF]))

        self.pulser = _Pulser(write, float(self.options["pulse_ms"]), int(self.options["reset_code"]),
                              float(self.options.get("gap_ms") or 0))
        self.pulser.write(int(self.options["reset_code"]))
        self.connected = True

    def send_marker(self, marker: Marker) -> None:
        code = resolve_code(marker, self.options.get("code_map") or {})
        if code is not None:
            self.pulser.send(code)

    def close(self) -> None:
        super().close()
        try:
            self.ser.close()
        except Exception:
            pass

    def info(self) -> dict[str, Any]:
        return {"port": self.port, "protocol": self.options["protocol"]}


@register
class ParallelPort(Device):
    type_name = "parallel_port"
    description = "TTL triggers on a parallel (LPT) port: inpoutx64 on Windows, /dev/parport on Linux."
    capabilities = {"markers", "ttl"}
    options_schema = {
        "address": {"type": "str", "default": "0x378", "help": "port address (Windows) or /dev/parport0 (Linux)"},
        "pulse_ms": {"type": "float", "default": 10.0},
        "reset_code": {"type": "int", "default": 0},
        "code_map": {"type": "dict", "default": {}},
        "gap_ms": {"type": "float", "default": 0.0,
                   "help": "reset the lines this long before a marker that comes while the previous pulse is on"},
    }

    def connect(self) -> None:
        addr = str(self.options["address"])
        if sys.platform.startswith("win"):
            import ctypes
            try:
                dll = ctypes.windll.inpoutx64  # type: ignore[attr-defined]
            except OSError as e:
                raise DeviceError("inpoutx64.dll not found (install it next to python.exe)") from e
            port = int(addr, 16)

            def write(code: int) -> None:
                dll.Out32(port, code & 0xFF)
        else:
            try:
                import parallel  # pyparallel
            except ImportError as e:
                raise DeviceError("pyparallel is required on Linux: pip install pyparallel") from e
            dev = addr if addr.startswith("/dev") else "/dev/parport0"
            self._p = parallel.Parallel(dev)

            def write(code: int) -> None:
                self._p.setData(code & 0xFF)

        self.pulser = _Pulser(write, float(self.options["pulse_ms"]), int(self.options["reset_code"]),
                              float(self.options.get("gap_ms") or 0))
        self.pulser.write(int(self.options["reset_code"]))
        self.connected = True

    def send_marker(self, marker: Marker) -> None:
        code = resolve_code(marker, self.options.get("code_map") or {})
        if code is not None:
            self.pulser.send(code)


@register
class LoopbackTrigger(Device):
    """Records the codes it would have sent. Used in tests and dry runs."""

    type_name = "ttl_loopback"
    description = "Virtual TTL output that logs pulses (for dry runs and testing code maps)."
    capabilities = {"markers", "ttl"}
    options_schema = {"code_map": {"type": "dict", "default": {}}}

    def connect(self) -> None:
        self.sent: list[tuple[float, int]] = []
        self.add_stream("ttl", ["code"], 0.0, "Markers", time_base="master")
        self.connected = True

    def send_marker(self, marker: Marker) -> None:
        code = resolve_code(marker, self.options.get("code_map") or {})
        if code is not None:
            t = self.clock()
            self.sent.append((t, code))
            self.emit("ttl", t, [code], sync=False)


def resolve_code(marker: Marker, code_map: dict[str, int]) -> int | None:
    if marker.label in code_map:
        return int(code_map[marker.label])
    if marker.code is not None:
        return int(marker.code)
    return None


def busy_wait(seconds: float) -> None:  # pragma: no cover - used by hardware latency tests
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


def ttl_output(owner: Device, kind: str, port: str = "", baudrate: int = 115200, protocol: str = "byte",
               pulse_ms: float = 10.0, gap_ms: float = 0.0) -> Device | None:
    """The trigger output a recording device (MindWare, g.tec) wraps: a serial trigger box, a parallel port or the
    virtual loopback, connected. ``kind`` none (or empty) gives None. Codes are resolved by the owner."""
    common: dict[str, Any] = {"pulse_ms": pulse_ms, "code_map": {}, "gap_ms": gap_ms}
    if kind == "serial":
        out: Device = SerialTrigger(owner.id + ".ttl", {**common, "port": port, "baudrate": baudrate,
                                                        "protocol": protocol}, clock=owner.clock)
    elif kind == "parallel":
        out = ParallelPort(owner.id + ".ttl", {**common, "address": port or "0x378"}, clock=owner.clock)
    elif kind == "loopback":
        out = LoopbackTrigger(owner.id + ".ttl", {}, clock=owner.clock)
    elif kind in ("", "none", None):
        return None
    else:
        raise DeviceError(f"unknown trigger output '{kind}' (use serial, parallel or none)")
    out.connect()
    return out


def collision_note(owner_id: str, out: Device | None, receiver: str, srate: float | None) -> str:
    """One sentence about markers that came while the previous pulse was still on (empty when none did)."""
    p = getattr(out, "pulser", None)
    if p is None or not p.collisions:
        return ""
    late = max(p.delayed_ms) if p.delayed_ms else 0.0
    rate = f" at {srate:g} Hz" if srate else ""
    if p.gap > 0:
        return (f"{owner_id}: {p.collisions} of {p.sent} markers came while the previous pulse was still on (closer than "
                f"pulse_ms); EDGE cut the pulse short and reset the lines for {p.gap * 1000:g} ms before each, so "
                f"{receiver} logs them as separate events, up to {late:.0f} ms late in its file (events.jsonl has "
                f"their true times). Keep markers further apart or shorten pulse_ms")
    return (f"{owner_id}: {p.collisions} of {p.sent} markers came while the previous pulse was still on: {receiver} sees "
            f"the second code straight after the first, and misses it if both are the same code or less than one "
            f"sample{rate} apart. Keep markers further apart or shorten pulse_ms")
