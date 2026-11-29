"""A stand-in for ``pygds``, the Python wrapper g.tec installs with g.NEEDaccess (g.USBamp, g.HIamp, g.Nautilus),
for tests without an amplifier.

g.tec does not publish the pygds reference on the web (it is installed with g.NEEDaccess, next to its demo
scripts); the names and shapes below are the ones in that wrapper's demos and in public code that uses it:

* ``ConnectedDevices()`` → list of ``(serial, device_type, in_use)``; ``DEVICE_TYPE_GUSBAMP`` (1),
  ``DEVICE_TYPE_GHIAMP`` (2), ``DEVICE_TYPE_GNAUTILUS`` (3);
* ``GDS(gds_device=serial)`` connects (the first free amplifier when no serial is given) and holds its
  configuration as attributes: ``Name``, ``DeviceType``, ``SamplingRate``, ``NumberOfScans``, ``Channels`` (each with
  ``Acquire``, ``BipolarChannel``, ``BandpassFilterIndex``, ``NotchFilterIndex``) and, on a g.USBamp, ``Trigger``
  (the digital inputs as an extra last channel);
* ``GetSupportedSamplingRates()`` → one ``{rate: recommended NumberOfScans}`` per amplifier;
  ``SetConfiguration()`` applies the attributes; ``GetChannelNames()`` → one list of names per amplifier;
* ``GetData(scanCount, more=None)``: without ``more`` returns ``scanCount`` scans (rows) × acquired channels, in µV;
  with ``more`` calls ``more(block)`` with each block of ``scanCount`` scans for as long as it returns True;
* ``GetImpedance()`` → one list of electrode impedances in Ω per amplifier (not while acquiring);
* ``Close()``.

Simulation controls (not in pygds): ``SIM`` (the amplifiers connected, their montage, impedances, the trigger box
wired into the digital inputs, clock drift, ``SIM.disconnect()``). ``EDGE_FAKE_PYGDS`` (JSON) configures it in a
subprocess, e.g. ``{"model": "g.Nautilus", "channels": 16}``.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from typing import Any

try:
    from . import eeg_sim
except ImportError:
    import eeg_sim                 # type: ignore[no-redef]

__version__ = "1.x (EDGE test fake)"

DEVICE_TYPE_NOT_SUPPORTED = 0
DEVICE_TYPE_GUSBAMP = 1
DEVICE_TYPE_GHIAMP = 2
DEVICE_TYPE_GNAUTILUS = 3

MODELS = {
    "g.USBamp": {"type": DEVICE_TYPE_GUSBAMP, "channels": 16, "serial": "UB-2014.05.01",
                 "rates": {32: 1, 64: 2, 128: 4, 256: 8, 512: 16, 600: 32, 1200: 64, 2400: 128, 4800: 256,
                           9600: 512, 19200: 512, 38400: 512}},
    "g.HIamp": {"type": DEVICE_TYPE_GHIAMP, "channels": 64, "serial": "HA-2015.07.11",
                "rates": {256: 8, 512: 16, 600: 20, 1200: 40, 2400: 80, 4800: 160, 9600: 320, 19200: 640, 38400: 1280}},
    "g.Nautilus": {"type": DEVICE_TYPE_GNAUTILUS, "channels": 32, "serial": "NA-2016.03.21",
                   "rates": {250: 8, 500: 15}},
}
MONTAGE = ["Fz", "Cz", "Pz", "Oz", "C3", "C4", "P3", "P4", "F3", "F4", "O1", "O2", "T7", "T8", "FCz", "CPz"]


class ChannelConfig:
    def __init__(self) -> None:
        self.Acquire = True
        self.BipolarChannel = -1
        self.BandpassFilterIndex = -1
        self.NotchFilterIndex = -1


class _Sim:
    def __init__(self) -> None:
        self.reset()

    def reset(self, **cfg: Any) -> None:
        try:
            env = json.loads(os.environ.get("EDGE_FAKE_PYGDS") or "{}")
        except ValueError:
            env = {}
        cfg = {**env, **cfg}
        self.model = str(cfg.get("model", "g.USBamp"))
        m = MODELS[self.model]
        self.n_channels = int(cfg.get("channels", m["channels"]))
        self.serial = str(cfg.get("serial", m["serial"]))
        self.present = bool(cfg.get("present", True))
        self.in_use = bool(cfg.get("in_use", False))
        self.drift_ppm = float(cfg.get("drift_ppm", -40.0))
        self.usb_latency = float(cfg.get("usb_latency", 0.004))
        names = list(cfg.get("names") or (MONTAGE + [f"Ch{i}" for i in range(17, 300)])[:self.n_channels])
        self.names = names
        self.brain = eeg_sim.Brain(names, seed=int(cfg.get("seed", 5)), offset_uv=float(cfg.get("offset_uv", 0.0)))
        for k, v in (cfg.get("faults") or {}).items():
            self.brain.faults[k] = v
        rng = random.Random(11)
        self.impedance_ohm = {n: rng.uniform(2500, 7500) for n in names}
        for k, v in (cfg.get("impedance_kohm") or {}).items():
            self.impedance_ohm[k] = float(v) * 1000
        self.trigger_box = None           # a tests.fakes.trigger_box.TriggerBox wired into the digital inputs
        self.connected = True
        self.acquiring = False

    def disconnect(self) -> None:
        """The USB cable is pulled (or the amplifier switched off) during acquisition."""
        self.connected = False


SIM = _Sim()


def ConnectedDevices() -> list[tuple[str, int, bool]]:
    if not SIM.present:
        return []
    return [(SIM.serial, MODELS[SIM.model]["type"], SIM.in_use)]


class GDS:
    def __init__(self, gds_device: str | None = None, **_: Any) -> None:
        if not SIM.present:
            raise RuntimeError("GDS_GetConnectedDevices: no device connected")
        if gds_device not in (None, "", SIM.serial):
            raise RuntimeError(f"GDS_Connect: device {gds_device} not found")
        if SIM.in_use:
            raise RuntimeError(f"GDS_Connect: device {SIM.serial} is in use by another client")
        m = MODELS[SIM.model]
        self.Name = SIM.serial
        self.DeviceType = m["type"]
        self.SamplingRate, self.NumberOfScans = sorted(m["rates"].items())[0]
        self.Channels = [ChannelConfig() for _ in range(SIM.n_channels)]
        if m["type"] == DEVICE_TYPE_GUSBAMP:
            self.Trigger = False
        self.Counter = False
        self._applied: dict[str, Any] = {}
        self._rng = random.Random(3)
        SIM.in_use = True

    def GetSupportedSamplingRates(self) -> list[dict[int, int]]:
        return [dict(MODELS[SIM.model]["rates"])]

    def SetConfiguration(self) -> None:
        rates = MODELS[SIM.model]["rates"]
        if int(self.SamplingRate) not in rates:
            raise RuntimeError(f"GDS_SetConfiguration: sampling rate {self.SamplingRate} not supported")
        self._applied = {"rate": int(self.SamplingRate), "scans": int(self.NumberOfScans),
                         "acquire": [c.Acquire for c in self.Channels], "trigger": bool(getattr(self, "Trigger", False))}

    def GetChannelNames(self) -> list[list[str]]:
        acq = self._applied.get("acquire") or [c.Acquire for c in self.Channels]
        return [[n for n, a in zip(SIM.names, acq) if a]]

    def GetImpedance(self, *_: Any) -> list[list[float]]:
        if SIM.acquiring:
            raise RuntimeError("GDS_GetImpedance: not possible during acquisition")
        if not SIM.connected:
            raise RuntimeError("GDS_GetImpedance: device disconnected")
        return [[round(SIM.impedance_ohm[n] * self._rng.uniform(0.97, 1.03), 1) for n in SIM.names]]

    def GetData(self, scanCount: int, more: Any = None):
        if not self._applied:
            raise RuntimeError("GDS_StartAcquisition: SetConfiguration first")
        rate = self._applied["rate"]
        acq = self._applied["acquire"]
        trig = self._applied["trigger"]
        clock = eeg_sim.SampleClock(rate, SIM.drift_ppm)
        SIM.acquiring = True
        k = 0
        try:
            while True:
                block = []
                for _ in range(int(scanCount)):
                    t = clock.master_time(k)
                    while eeg_sim.now() < t + SIM.usb_latency:
                        if not SIM.connected:
                            time.sleep(0.1)
                            raise RuntimeError("GDS_GetData: the device was disconnected (GDS_ERROR_DEVICE_NOT_FOUND)")
                        time.sleep(0.002)
                    v = SIM.brain.sample(t)
                    row = [x for x, a in zip(v, acq) if a]
                    if trig:
                        row.append(float(SIM.trigger_box.value_at(t)) if SIM.trigger_box is not None else 0.0)
                    block.append(row)
                    k += 1
                if more is None:
                    return block
                if not more(block):
                    return None
        finally:
            SIM.acquiring = False

    def Close(self) -> None:
        SIM.in_use = False


_lock = threading.Lock()
