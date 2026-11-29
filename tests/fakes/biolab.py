"""A stand-in for MindWare BioLab (3.3) and a BioNex, for tests without the hardware.

What it does, as the BioLab 3.3 User Reference Guide (Section 2 Part 2 "Events", Appendix D "UDP Events") and
MindWare's knowledge base (KB0059 UDP commands, KB0080 event file format, KB0097 triggers into a BioNex) describe it:

* **synchronous digital events**: the BioNex samples its 8 Digital I/O lines with the data, at the acquisition's
  sample rate (500 Hz by default here). In *Summary* mode the lines are one event channel whose value is the code
  (1-255); an event is logged when the value changes to a non-zero code. Wire ``TriggerBox`` (trigger_box.py) into
  it: ``FakeBioLab(trigger_box=box)``;
* **UDP events** (Appendix D): once a file path is selected BioLab listens on UDP port 1776. One command per
  packet, no newline: ``START`` (only when Trigger Mode is Off and acquisition hasn't started), ``STOP``,
  ``E:Event Source,Value,0`` (logs an event), ``PING`` (answers ``PONG``). Valid commands are answered ``OK``;
  a command that is recognised but invalid ``ERROR`` and a message;
* **Export Events**: the event file of the recording in MindWare's *relative time* format (KB0080: tab-delimited,
  columns ``Event Type``, ``Name``, ``Time`` in seconds from the start of the data file), as BioLab's Export Events
  and MindWare's analysis applications (HRV, EDA, IMP 3.2+) use it;
* the physiology a BioNex records (ECG, skin conductance, respiration, impedance cardiography), optionally
  published on LSL as a lab-made bridge would (MindWare does not document an LSL output; see docs/DEVICES.md).

Not in BioLab: ``drop()`` (BioLab is closed: no more answers), the network delay of UDP events.
"""

from __future__ import annotations

import random
import socket
import threading
import time
from typing import Any

try:
    from . import eeg_sim
except ImportError:
    import eeg_sim                 # type: ignore[no-redef]


class FakeBioLab:
    def __init__(self, srate: float = 500.0, trigger_box: Any = None, udp: bool = True, udp_port: int = 0,
                 file_selected: bool = True, trigger_mode: str = "off", event_mode: str = "summary",
                 udp_delay: float = 0.002, lsl: bool = False, lsl_name: str = "BioLab", drift_ppm: float = 30.0):
        self.srate = float(srate)
        self.box = trigger_box
        self.file_selected = file_selected
        self.trigger_mode = trigger_mode
        self.event_mode = event_mode
        self.udp_delay = udp_delay
        self.drift_ppm = drift_ppm
        self.acquiring = False
        self.t0: float | None = None           # master time of the first sample of the data file
        self.events: list[dict[str, Any]] = []     # {time (s from file start), type, name}
        self.received: list[str] = []
        self.replies: list[str] = []
        self.body = eeg_sim.Body()
        self._stop = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        self.sock = None
        self.port = None
        if udp:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind(("127.0.0.1", udp_port))
            self.sock.settimeout(0.05)
            self.port = self.sock.getsockname()[1]
            threading.Thread(target=self._serve, daemon=True).start()
        self.lsl_outlet = None
        if lsl:
            import pylsl
            info = pylsl.StreamInfo(lsl_name, "Physio", len(eeg_sim.Body.CHANNELS), self.srate, pylsl.cf_float32,
                                    "biolab-bridge")
            chs = info.desc().append_child("channels")
            for n, u in zip(eeg_sim.Body.CHANNELS, eeg_sim.Body.UNITS):
                c = chs.append_child("channel")
                c.append_child_value("label", n)
                c.append_child_value("unit", u)
            self.lsl_outlet = pylsl.StreamOutlet(info, chunk_size=10)

    # ------------------------------------------------------------------ acquisition
    def start(self) -> None:
        """The researcher presses Start (or a START command / a trigger starts it)."""
        if self.acquiring:
            return
        self.acquiring = True
        self.clock = eeg_sim.SampleClock(self.srate, self.drift_ppm)
        self.t0 = self.clock.t0
        threading.Thread(target=self._acquire, daemon=True).start()

    def stop(self) -> None:
        self.acquiring = False

    def _acquire(self) -> None:
        k, prev, chunk, stamps = 0, 0, [], []
        while self.acquiring and not self._stop.is_set():
            due = self.clock.samples_due()
            if k >= due:
                time.sleep(0.002)
                continue
            while k < due:
                t = self.clock.master_time(k)
                v = self.box.value_at(t) if self.box is not None else 0
                if v != prev and v:
                    with self._lock:
                        self.events.append({"time": k / self.srate, "type": "Digital I/O 1", "name": str(v),
                                            "code": v, "source": "digital"})
                prev = v
                if self.lsl_outlet is not None:
                    chunk.append(self.body.sample(t))
                    stamps.append(t)
                k += 1
            if self.lsl_outlet is not None and chunk:
                for row, ts in zip(chunk, stamps):
                    self.lsl_outlet.push_sample(row, ts)
                chunk, stamps = [], []

    # ------------------------------------------------------------------ UDP (Appendix D)
    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(2048)
            except (socket.timeout, OSError):
                continue
            t_rx = eeg_sim.now() + self.udp_delay * random.random()
            if self._closed or not self.file_selected:
                continue                 # BioLab only listens once a file path is selected
            cmd = data.decode("ascii", "replace")
            self.received.append(cmd)
            reply = self._handle(cmd, t_rx)
            if reply:
                self.replies.append(reply)
                try:
                    self.sock.sendto(reply.encode("ascii"), addr)
                except OSError:
                    pass

    def _handle(self, cmd: str, t: float) -> str:
        if cmd != cmd.strip() or "\n" in cmd or "\r" in cmd:
            return "ERROR command must not contain newline or other characters"
        if cmd == "PING":
            return "PONG"
        if cmd == "START":
            if self.trigger_mode != "off":
                return "ERROR START is not valid when Trigger Mode is not Off"
            if self.acquiring:
                return "ERROR acquisition has already started"
            self.start()
            return "OK"
        if cmd == "STOP":
            if not self.acquiring:
                return "ERROR no data is being acquired"
            self.stop()
            return "OK"
        if cmd.startswith("E:"):
            parts = cmd[2:].split(",")
            if len(parts) != 3 or parts[2] != "0" or not parts[0] or not parts[1]:
                return "ERROR an event command is E:Event Source,Value,0"
            if not self.acquiring:
                return "ERROR no data is being acquired"
            with self._lock:
                self.events.append({"time": t - self.t0, "type": parts[0], "name": parts[1], "source": "udp"})
            return "OK"
        return "ERROR unknown command"

    # ------------------------------------------------------------------ export
    def export_events(self, path: Any) -> None:
        """Export Events: MindWare's relative-time event file (KB0080)."""
        lines = ["Event Type\tName\tTime", "Start\tAcquisition Start\t0.000"]
        with self._lock:
            for e in sorted(self.events, key=lambda e: e["time"]):
                lines.append(f"{e['type']}\t{e['name']}\t{e['time']:.3f}")
        with open(path, "w", newline="", encoding="latin-1") as f:
            f.write("\r\n".join(lines) + "\r\n")

    def digital_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self.events if e["source"] == "digital"]

    def udp_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self.events if e["source"] == "udp"]

    def drop(self) -> None:
        """BioLab is closed (or its computer drops off the network): no more answers."""
        self._closed = True

    def close(self) -> None:
        self._stop.set()
        self.acquiring = False
        if self.sock is not None:
            self.sock.close()
