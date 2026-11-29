"""What the fake amplifiers record: a simulated participant's EEG (and physiology), on a sample clock that drifts.

Shared by ``UnicornPy.py``, ``pygds.py`` and ``biolab.py`` (test stand-ins, not part of EDGE):

* :class:`SampleClock`  when sample *k* is taken, on EDGE's master clock (``edge.clock.now``), for an amplifier
  whose crystal runs ``drift_ppm`` fast or slow;
* :class:`Brain`  per-channel EEG in µV: a DC offset (the Unicorn and most DC-coupled amplifiers record one, a few
  mV), white noise, a little mains hum, and event-related potentials after each stimulus the test tells it about
  (an N1 at ~100 ms for every tone, a P3 at ~300 ms for the rare one, largest at Pz), plus channel faults
  (``flat``, ``noisy``, ``line`` noise, ``railing``) to exercise the signal-quality display;
* :class:`Body`  ECG (mV), skin conductance (µS), respiration, impedance cardiography (Z0 Ω, dZ/dt Ω/s).
"""

from __future__ import annotations

import math
import random
import threading
from collections import deque
from typing import Any

from edge.clock import now

# how strongly each scalp site picks up the P3 (parietal maximum) and the N1 (fronto-central)
P3_WEIGHT = {"pz": 1.0, "cz": 0.7, "p3": 0.85, "p4": 0.85, "po7": 0.6, "po8": 0.6, "oz": 0.4, "fz": 0.35,
             "c3": 0.55, "c4": 0.55}
N1_WEIGHT = {"fz": 0.9, "cz": 1.0, "c3": 0.7, "c4": 0.7, "pz": 0.5, "p3": 0.4, "p4": 0.4, "po7": 0.3, "po8": 0.3,
             "oz": 0.2}


class SampleClock:
    """Sample k of an acquisition that started at master time ``t0`` is taken at ``t0 + k / (srate * (1 + ppm))``."""

    def __init__(self, srate: float, drift_ppm: float = 0.0):
        self.srate = float(srate)
        self.drift = float(drift_ppm) * 1e-6
        self.t0 = now()

    def restart(self) -> None:
        self.t0 = now()

    def master_time(self, k: int) -> float:
        return self.t0 + k / (self.srate * (1.0 + self.drift))

    def samples_due(self, t: float | None = None) -> int:
        """How many samples have been taken by master time ``t``."""
        t = now() if t is None else t
        return max(0, int((t - self.t0) * self.srate * (1.0 + self.drift)))


class Brain:
    def __init__(self, channels: list[str], seed: int = 1, offset_uv: float = 3650.0, noise_uv: float = 5.0,
                 line_uv: float = 0.8, line_hz: float = 50.0, p3_uv: float = 12.0, n1_uv: float = -5.0):
        self.channels = list(channels)
        self.rng = random.Random(seed)
        self.offset = [offset_uv + self.rng.uniform(-30, 30) for _ in channels]
        self.noise, self.line_uv, self.line_hz = noise_uv, line_uv, line_hz
        self.p3_uv, self.n1_uv = p3_uv, n1_uv
        self.faults: dict[str, str] = {}
        self._stims: deque = deque()
        self._lock = threading.Lock()
        low = [c.lower() for c in channels]
        self._p3w = [P3_WEIGHT.get(c, 0.5) for c in low]
        self._n1w = [N1_WEIGHT.get(c, 0.5) for c in low]

    def stimulus(self, t_master: float, label: str) -> None:
        """A stimulus the participant perceived at master time ``t_master``: ``deviant`` (or anything with 'deviant',
        'target', 'rare' in it) evokes a P3; every stimulus an N1."""
        rare = any(w in str(label).lower() for w in ("deviant", "target", "rare", "oddball"))
        with self._lock:
            self._stims.append((t_master, rare))

    def _erp(self, t: float) -> tuple[float, float]:
        n1 = p3 = 0.0
        with self._lock:
            while self._stims and t - self._stims[0][0] > 1.0:
                self._stims.popleft()
            stims = list(self._stims)
        for ts, rare in stims:
            dt = t - ts
            if dt < 0 or dt > 0.9:
                continue
            n1 += math.exp(-((dt - 0.10) ** 2) / (2 * 0.025 ** 2))
            if rare:
                p3 += math.exp(-((dt - 0.30) ** 2) / (2 * 0.06 ** 2))
        return n1, p3

    def sample(self, t_master: float, test_signal: bool = False) -> list[float]:
        """One sample of every channel (µV) at master time ``t_master``."""
        if test_signal:       # the amplifier's internal test signal: a square wave on every channel
            v = 50.0 if (t_master % 1.0) < 0.5 else -50.0
            return [v] * len(self.channels)
        n1, p3 = self._erp(t_master)
        hum = math.sin(2 * math.pi * self.line_hz * t_master)
        out = []
        for i, c in enumerate(self.channels):
            f = self.faults.get(c)
            if f == "flat":
                out.append(0.0)
                continue
            if f == "railing":
                out.append(750000.0)
                continue
            v = self.offset[i] + self.rng.gauss(0, self.noise * (12 if f == "noisy" else 1))
            v += (self.line_uv * (60 if f == "line" else 1)) * hum
            v += self.n1_uv * self._n1w[i] * n1 + self.p3_uv * self._p3w[i] * p3
            out.append(v)
        return out


class Body:
    """Cardiovascular and electrodermal signals as a MindWare BioNex records them."""

    CHANNELS = ["ECG", "GSC", "Resp", "Z0", "dZ/dt"]
    UNITS = ["mV", "µS", "a.u.", "Ω", "Ω/s"]

    def __init__(self, seed: int = 2, heart_rate: float = 68.0):
        self.rng = random.Random(seed)
        self.hr = heart_rate / 60.0
        self.scl = 6.0
        self._resp = []

    def sample(self, t: float) -> list[float]:
        ph = (t * self.hr) % 1.0
        ecg = 1.1 * math.exp(-((ph - 0.3) ** 2) / 0.0003) - 0.12 * math.exp(-((ph - 0.27) ** 2) / 0.0002) \
            + 0.22 * math.exp(-((ph - 0.6) ** 2) / 0.004) + self.rng.gauss(0, 0.015)
        self.scl += (6.0 - self.scl) * 0.0004 + self.rng.gauss(0, 0.001)
        resp = math.sin(2 * math.pi * 0.25 * t)
        z0 = 25.0 + 0.3 * resp
        dzdt = 1.6 * math.exp(-((ph - 0.38) ** 2) / 0.001) + self.rng.gauss(0, 0.02)
        return [ecg, self.scl, resp, z0, dzdt]


def as_list(x: Any) -> list[Any]:
    return list(x) if isinstance(x, (list, tuple)) else [x]
