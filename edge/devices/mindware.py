"""MindWare physiology: BioLab acquisition with a BioNex (ECG, impedance cardiography, skin conductance,
respiration, EMG modules) or MindWare Mobile devices.

BioLab acquires and stores the physiology itself. EDGE gets its events into BioLab in the ways MindWare documents:

1. **TTL codes into the BioNex Digital I/O** (``trigger: serial`` or ``parallel``; sample-exact): a trigger box or a
   parallel port wired into the BioNex's DB-25 *Digital I/O* port. In BioLab: Configuration > Events >
   Synchronous Events, Event Mode **Summary** (the 8 lines are one event channel with codes 1-255, sampled with the
   data). BioLab 3.3 User Guide, Section 2 Part 2a; MindWare KB0097.
2. **UDP events** (``trigger: udp``; network timing, not sample-exact): BioLab 3.3+ listens on UDP port 1776 once a
   file path is selected and logs ``E:Event Source,Value,0`` commands as events (Configuration > Events > Network
   Events > UDP Events on). It answers OK, PONG to PING, ERROR otherwise. MindWare measured a mean delay of 6 ms
   (SD 22 ms, up to 245 ms) on a busy network and says UDP events are no substitute for event lines when timing must
   be precise (BioLab 3.3 User Guide Appendix D; KB0059). ``udp_start`` also starts/stops the BioLab recording with
   the session (START/STOP; only when BioLab's Trigger Mode is Off).
3. **Live data** (optional, ``lsl_name`` / ``lsl_type``): MindWare does not document an LSL output; a lab-made
   bridge that publishes BioLab's channels on LSL is recorded into the session on EDGE's clock.

After the session EDGE writes ``mindware_events.txt``: every marker as a MindWare event file (relative time,
tab-delimited ``Event Type``, ``Name``, ``Time``: KB0080), for the analysis applications' *Use Event File* (HRV, EDA,
IMP 3.2 and later). Its times are seconds from the start of the BioLab file when EDGE knows it (``edge align`` with
BioLab's exported events, or ``udp_start``), else from the session start (its first row says which).
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any

from ..events import Marker
from . import register
from .base import Device, DeviceError
from .lsl import LSLInlet

UDP_PORT = 1776
EVENT_FILE = "mindware_events.txt"
BIOLAB_UDP_HELP = ("in BioLab: Configuration > Events > Network Events, turn UDP Events on; then select a file path on "
                   "the Acquisition screen (BioLab only listens after that); allow UDP port 1776 in that computer's "
                   "firewall")


class BioLabUDP:
    """The UDP command channel to BioLab (Appendix D): one command per packet, no newline; answers OK / PONG / ERROR."""

    def __init__(self, host: str, port: int = UDP_PORT, log=None):
        self.addr = (host, int(port))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.1)
        self.log = log
        self.sent = 0
        self.ok = 0
        self.pong = 0
        self.errors: list[str] = []
        self.rtt_ms: list[float] = []
        self._pending: list[tuple[float, str]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start_reader(self) -> None:
        self._thread = threading.Thread(target=self._read, name="biolab-udp", daemon=True)
        self._thread.start()

    def send(self, cmd: str) -> None:
        with self._lock:
            self._pending.append((time.perf_counter(), cmd))
            self.sent += 1
        self.sock.sendto(cmd.encode("ascii", "replace"), self.addr)

    def _read(self) -> None:
        while not self._stop.is_set():
            try:
                data, _ = self.sock.recvfrom(2048)
            except (socket.timeout, OSError):
                continue
            self._answer(data.decode("ascii", "replace").strip())

    def _answer(self, reply: str) -> None:
        with self._lock:
            t0, cmd = self._pending.pop(0) if self._pending else (None, "?")
        if t0 is not None:
            self.rtt_ms.append((time.perf_counter() - t0) * 1e3)
        if reply == "OK":
            self.ok += 1
        elif reply == "PONG":
            self.pong += 1
        else:
            msg = f"BioLab answered '{reply}' to '{cmd}'"
            self.errors.append(msg)
            if self.log:
                self.log(msg)

    def ping(self, timeout: float = 1.0) -> bool:
        """PING -> PONG, synchronously (before the reader runs)."""
        end = time.monotonic() + timeout
        self.sock.sendto(b"PING", self.addr)
        while time.monotonic() < end:
            try:
                data, _ = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:          # e.g. ICMP port unreachable on localhost
                time.sleep(0.05)
                continue
            if data.strip() == b"PONG":
                return True
        return False

    def wait_idle(self, timeout: float = 0.5) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end and self._pending:
            time.sleep(0.005)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        self.sock.close()


def udp_event(source: str, value: str) -> str:
    """``E:Event Source,Value,0`` with the fields made safe (no commas, no line breaks, printable ASCII)."""
    def clean(x: str) -> str:
        x = re.sub(r"[,\r\n\t]", ";", str(x))
        return "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in x).strip() or "_"
    return f"E:{clean(source)},{clean(value)},0"


@register
class MindWare(Device):
    type_name = "mindware"
    description = "MindWare BioLab: codes via trigger box or UDP, live data via LSL."
    capabilities = {"markers", "stream", "ttl"}
    options_schema = {
        "trigger": {"type": "choice", "choices": ["serial", "parallel", "udp", "none", "loopback"], "default": "serial",
                    "help": "serial: a USB trigger box into the BioNex Digital I/O; parallel: a parallel port into "
                            "it; udp: BioLab's network events (not sample-exact); none: no events into BioLab"},
        "port": {"type": "str", "default": "", "help": "serial port of the trigger box (COM3 …) or the parallel port "
                                                       "address (0x378, /dev/parport0)"},
        "baudrate": {"type": "int", "default": 115200},
        "protocol": {"type": "choice", "choices": ["byte", "cedrus", "ascii"], "default": "byte"},
        "pulse_ms": {"type": "float", "default": 10.0, "help": "TTL pulse width; at least 2 BioLab samples"},
        "srate": {"type": "float", "default": 500.0,
                  "help": "BioLab's sample rate (Configuration screen), to check pulse widths and space close markers"},
        "code_map": {"type": "dict", "default": {}, "help": "label -> code for markers without a code"},
        "host": {"type": "str", "default": "127.0.0.1", "help": "udp / udp_start: the computer running BioLab"},
        "udp_port": {"type": "int", "default": UDP_PORT},
        "event_source": {"type": "str", "default": "EDGE", "help": "udp: the Event Source BioLab groups the events by"},
        "udp_value": {"type": "choice", "choices": ["label", "code"], "default": "label",
                      "help": "udp: what BioLab shows for each event: the marker's label or its code"},
        "udp_start": {"type": "bool", "default": False,
                      "help": "start and stop the BioLab recording with the session (UDP START/STOP; BioLab's Trigger "
                              "Mode must be Off); EDGE then knows when the BioLab file starts"},
        "event_file": {"type": "bool", "default": True,
                       "help": "write mindware_events.txt (MindWare event file) into the session folder"},
        "lsl_name": {"type": "str", "default": "", "help": "LSL stream name of live MindWare data (optional)"},
        "lsl_type": {"type": "str", "default": "", "help": "LSL stream type of live MindWare data (optional)"},
    }

    @classmethod
    def planned_streams(cls, options=None):
        o = cls.resolve_options(options or {})
        if not (o.get("lsl_name") or o.get("lsl_type")):
            return []
        return [{"name": o.get("lsl_name") or o.get("lsl_type"), "kind": "Physio", "channels": None, "srate": None,
                 "what": "live physiology channels from BioLab (via an LSL bridge)"}]

    @classmethod
    def records_note(cls, options=None):
        o = cls.resolve_options(options or {})
        t = o.get("trigger")
        if t in ("serial", "parallel"):
            return ("sends event codes (TTL) into the BioNex Digital I/O, which BioLab records with the physiology; "
                    f"writes {EVENT_FILE} for MindWare's analysis apps")
        if t == "udp":
            return ("sends every marker to BioLab as a UDP network event (timing to a few ms, not sample-exact); "
                    f"writes {EVENT_FILE} for MindWare's analysis apps")
        return f"writes {EVENT_FILE} (every marker as a MindWare event file) for MindWare's analysis apps"

    # ------------------------------------------------------------ checks
    @classmethod
    def software_problem(cls, options=None) -> tuple[str, str] | None:
        import importlib.util
        o = cls.resolve_options(options or {})
        if o.get("trigger") == "serial" and importlib.util.find_spec("serial") is None:
            return "pyserial (for the trigger box) is not installed", "pip install pyserial"
        if (o.get("lsl_name") or o.get("lsl_type")) and importlib.util.find_spec("pylsl") is None:
            return "pylsl (for the live LSL data) is not installed", "pip install pylsl"
        return None

    @classmethod
    def validate_options(cls, spec, exp) -> list:
        from ..model import Issue
        from .gtec import _code_fit_issues
        where = f"devices.{spec.id}"
        o = cls.resolve_options(getattr(spec, "options", None) or {})
        out = []
        prob = cls.software_problem(o)
        if prob:
            out.append(Issue("warning", where, f"device '{spec.id}' can't connect on this computer: {prob[0]}",
                             hint=prob[1] + ". Test runs simulate it meanwhile"))
        t = o.get("trigger")
        rate = float(o.get("srate") or 500.0)
        if t in ("serial", "parallel"):
            if float(o.get("pulse_ms") or 0) < 2000.0 / rate:
                out.append(Issue("warning", f"{where}.pulse_ms", f"a {o.get('pulse_ms')} ms pulse is shorter than 2 "
                                 f"samples at {rate:g} Hz: BioLab can miss events",
                                 hint=f"use at least {2000.0 / rate:.0f} ms, or set srate to BioLab's sample rate"))
            out += _code_fit_issues(exp, o, where, 8, "BioLab (Summary event mode)")
        if t == "udp":
            out.append(Issue("info", where, "UDP events reach BioLab a few ms late (MindWare measured 6 ms on average, "
                             "up to 245 ms on a busy network)",
                             hint="for sample-exact events wire a trigger box into the BioNex Digital I/O "
                                  "(trigger: serial)"))
        return out

    # ------------------------------------------------------------ connect
    def connect(self) -> None:
        o = self.options
        kind = o["trigger"]
        self.trigger: Device | None = None
        self.udp: BioLabUDP | None = None
        self.start_sent: float | None = None
        self.stop_sent: float | None = None
        self._big_codes: set[int] = set()
        if kind in ("serial", "parallel", "loopback"):
            from .triggers import ttl_output
            rate = float(o.get("srate") or 500.0)
            try:
                self.trigger = ttl_output(self, kind, port=str(o["port"] or ""), baudrate=int(o["baudrate"]),
                                          protocol=o["protocol"], pulse_ms=float(o["pulse_ms"]),
                                          gap_ms=max(1.0, 2000.0 / rate))
            except DeviceError as e:
                raise DeviceError(f"the trigger output into the BioNex could not be opened: {e}") from e
        elif kind not in ("udp", "none"):
            raise DeviceError(f"unknown trigger '{kind}' (use serial, parallel, udp or none)")
        if kind == "udp" or o.get("udp_start"):
            self.udp = BioLabUDP(str(o["host"] or "127.0.0.1"), int(o["udp_port"] or UDP_PORT), log=self._warn)
            if not self.udp.ping(1.0):
                self.udp.close()
                self.udp = None
                raise DeviceError(f"BioLab does not answer on {o['host']}:{o['udp_port']} (UDP PING): "
                                  f"{BIOLAB_UDP_HELP}")
            self.udp.start_reader()
        self.inlet: LSLInlet | None = None
        if o["lsl_name"] or o["lsl_type"]:
            self.inlet = LSLInlet(self.id, {"name": o["lsl_name"], "stream_type": o["lsl_type"]}, clock=self.clock)
            self.inlet._sinks = self._sinks
            self.inlet._qbuf = self._qbuf
            self.inlet.session = self.session
            self.inlet.errors = self.errors
            try:
                self.inlet.connect()
            except DeviceError as e:
                raise DeviceError(f"MindWare live stream not found on LSL: {e}. MindWare does not publish LSL "
                                  "itself: start the bridge program that does, or remove lsl_name / lsl_type") from e
            self.streams = self.inlet.streams
            self.n_samples = self.inlet.n_samples
            self.latest = self.inlet.latest
        self.connected = True

    def _warn(self, msg: str) -> None:
        if self.session is not None:
            try:
                self.session.log(f"[edge] WARNING {self.id}: {msg}")
            except Exception:
                pass

    def start(self) -> None:
        if self.udp is not None and self.options.get("udp_start"):
            self.start_sent = self.clock()
            self.udp.send("START")
            self.udp.wait_idle(0.5)
        if self.inlet:
            self.inlet.start()
        self.recording = True

    @property
    def takes_markers(self) -> bool:
        return self.trigger is not None or (self.udp is not None and self.options["trigger"] == "udp")

    def send_marker(self, marker: Marker) -> None:
        from .triggers import resolve_code
        if self.trigger is not None:
            code = resolve_code(marker, self.options.get("code_map") or {})
            if code is None:
                return
            if not 0 < code <= 255:
                self._big_codes.add(code)
            if hasattr(self.trigger, "pulser"):
                self.trigger.pulser.send(code & 0xFF)
            else:
                self.trigger.send_marker(Marker(marker.label, marker.time, code=code & 0xFF))
        elif self.udp is not None and self.options["trigger"] == "udp":
            if self.options["udp_value"] == "code":
                code = resolve_code(marker, self.options.get("code_map") or {})
                value = str(code if code is not None else marker.label)
            else:
                value = marker.label
            self.udp.send(udp_event(self.options["event_source"], value))

    def stop(self) -> None:
        if self.udp is not None and self.options.get("udp_start") and self.recording:
            self.stop_sent = self.clock()
            self.udp.send("STOP")
            self.udp.wait_idle(0.5)
        elif self.udp is not None:
            self.udp.wait_idle(0.5)
        self.recording = False
        notes = []
        from .triggers import collision_note
        c = collision_note(self.id, self.trigger, "BioLab", float(self.options.get("srate") or 500.0))
        if c:
            notes.append(c)
        if self._big_codes:
            notes.append(f"{self.id}: codes {sorted(self._big_codes)[:6]} don't fit BioLab's 8 event lines (1-255); "
                         "BioLab recorded them cut to 8 bits")
        if self.udp is not None and self.udp.errors:
            notes.append(f"{self.id}: BioLab refused {len(self.udp.errors)} UDP command(s); first: {self.udp.errors[0]}")
        if self.udp is not None and self.udp.sent and self.udp.ok + self.udp.pong < self.udp.sent - len(self.udp.errors):
            missing = self.udp.sent - self.udp.ok - self.udp.pong - len(self.udp.errors)
            notes.append(f"{self.id}: {missing} of {self.udp.sent} UDP commands got no answer from BioLab (lost on "
                         "the network, or BioLab stopped listening)")
        for msg in notes:
            self._warn(msg.split(": ", 1)[1] if msg.startswith(self.id + ": ") else msg)
            if self.session is not None:
                self.session.warnings.append(msg)

    def close(self) -> None:
        if self.inlet:
            self.inlet.close()
        if self.trigger:
            self.trigger.close()
        if self.udp:
            self.udp.close()
        super().close()
        if self.options.get("event_file", True) and self.session is not None and getattr(self.session, "data", None):
            try:
                res = write_event_file(self.session.data.root, start_sent=self.start_sent)
                self._warn_info(f"{EVENT_FILE} written ({res['events']} events, times {res['zero']})")
            except Exception as e:
                self.errors.append(f"{EVENT_FILE} could not be written: {type(e).__name__}: {e}")

    def _warn_info(self, msg: str) -> None:
        if self.session is not None:
            try:
                self.session.log(f"[edge] {self.id}: {msg}")
            except Exception:
                pass

    def finalize_clock(self):
        return self.clock_model  # LSL data is already master-aligned

    def info(self) -> dict[str, Any]:
        out: dict[str, Any] = {"trigger": self.options["trigger"], "live_stream": bool(getattr(self, "inlet", None))}
        if getattr(self, "udp", None) is not None:
            u = self.udp
            out["udp"] = {"host": u.addr[0], "port": u.addr[1], "sent": u.sent, "ok": u.ok, "errors": len(u.errors)}
            if u.rtt_ms:
                s = sorted(u.rtt_ms)
                out["udp"]["round_trip_ms_median"] = round(s[len(s) // 2], 2)
        if getattr(self, "start_sent", None) is not None:
            out["biolab_start_sent"] = self.start_sent
        if getattr(self, "trigger", None) is not None and hasattr(self.trigger, "pulser"):
            out["pulses"] = self.trigger.pulser.sent
            out["collisions"] = self.trigger.pulser.collisions
        return out


# ============================================================================ the event file for MindWare's apps
def _events(root: Path) -> list[dict[str, Any]]:
    out = []
    p = root / "events.jsonl"
    if not p.is_file():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _clean_field(x: Any) -> str:
    return re.sub(r"[\t\r\n]+", " ", str(x)).strip()


def write_event_file(root: str | Path, start_sent: float | None = None, out: str | Path | None = None) -> dict[str, Any]:
    """Write every marker of a session as a MindWare event file (relative time; KB0080): tab-delimited ``Event Type``,
    ``Name``, ``Time`` (seconds from the start of the BioLab data file), CRLF line ends, a ``Start`` row first.

    Time zero, best first: ``alignment.json`` (``edge align`` with BioLab's exported events: the BioLab clock itself,
    drift included); the moment EDGE sent BioLab its START command (``udp_start``; a few ms early); else the session
    start (then BioLab's file started at some other moment: run ``edge align`` to fix it). The Start row's name says
    which one was used."""
    root = Path(root)
    events = _events(root)
    meta: dict[str, Any] = {}
    try:
        meta = json.loads((root / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    if start_sent is None:
        for d in (meta.get("devices") or {}).values():
            if d.get("type") == "mindware" and (d.get("info") or {}).get("biolab_start_sent") is not None:
                start_sent = float(d["info"]["biolab_start_sent"])
                break
    to_biolab = None
    zero = ""
    try:
        al = json.loads((root / "alignment.json").read_text(encoding="utf-8"))
        m = al["model"]
        slope, offset = float(m.get("slope", 1.0)), float(m.get("offset", 0.0))
        # master = offset + slope * external (in s): the BioLab time of a master time, in seconds
        to_biolab = lambda t: (t - offset) / slope if slope else t - offset     # noqa: E731
        zero = "from the BioLab file start (edge align with BioLab's events)"
    except (OSError, ValueError, KeyError, TypeError):
        to_biolab = None
    if to_biolab is None and start_sent is not None:
        to_biolab = lambda t: t - start_sent     # noqa: E731
        zero = "from EDGE's START command to BioLab (a few ms early)"
    if to_biolab is None:
        t0 = next((float(e["time"]) for e in events if e.get("label") == "session_start"),
                  float(events[0]["time"]) if events else 0.0)
        to_biolab = lambda t: t - t0     # noqa: E731
        zero = "from the EDGE session start, not the BioLab file start: run edge align with BioLab's exported events"
    start_name = {"from the BioLab file start (edge align with BioLab's events)": "BioLab file start (aligned by EDGE)",
                  "from EDGE's START command to BioLab (a few ms early)": "BioLab START sent by EDGE"}.get(
        zero, "EDGE session start (not aligned to BioLab)")
    lines = ["Event Type\tName\tTime", f"Start\t{start_name}\t0.000"]
    n = 0
    for e in events:
        t = to_biolab(float(e["time"]))
        if t < 0:
            continue
        code = e.get("code")
        typ = "EDGE" if code is None else f"EDGE code {int(code)}"
        lines.append(f"{typ}\t{_clean_field(e.get('label', ''))}\t{t:.3f}")
        n += 1
    path = Path(out) if out else root / EVENT_FILE
    path.write_text("\r\n".join(lines) + "\r\n", encoding="cp1252", errors="replace", newline="")
    return {"path": str(path), "events": n, "zero": zero}
