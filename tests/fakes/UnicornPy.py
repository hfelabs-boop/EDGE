"""A stand-in for g.tec's Unicorn Python API (``UnicornPy``, shipped with the Unicorn Suite Hybrid Black), for tests
without a headset.

Names, shapes and units as g.tec publishes them (github.com/unicorn-bi/Unicorn-Suite-Hybrid-Black: the C API header
``unicorn.h``, whose constants and functions the Python API wraps one to one, the Unicorn Python acquisition example,
the Bluetooth protocol document and the Unicorn Recorder example data):

* constants ``SamplingRate`` (250), ``EEGChannelsCount`` (8), ``AccelerometerChannelsCount`` (3),
  ``GyroscopeChannelsCount`` (3), ``TotalChannelsCount`` (17), ``EEGConfigIndex`` 0, ``AccelerometerConfigIndex`` 8,
  ``GyroscopeConfigIndex`` 11, ``BatteryConfigIndex`` 14, ``CounterConfigIndex`` 15, ``ValidationConfigIndex`` 16,
  ``NumberOfDigitalOutputs`` 8, ``ErrorConnectionProblem`` …;
* ``GetAvailableDevices(onlyPaired)`` → list of serials ("UN-2019.05.08"); ``GetApiVersion()``;
* ``Unicorn(serial)`` (raises ``DeviceException`` when it can't be opened); ``GetConfiguration()`` →
  ``AmplifierConfiguration`` with ``Channels`` (``AmplifierChannel``: ``Name``, ``Unit``, ``Range``, ``Enabled``) named
  "EEG 1" … "EEG 8", "Accelerometer X|Y|Z", "Gyroscope X|Y|Z", "Battery Level", "Counter", "Validation Indicator";
  ``SetConfiguration``, ``GetNumberOfAcquiredChannels``, ``GetChannelIndex(name)``, ``GetDeviceInformation()``;
* ``StartAcquisition(testSignalEnabled)``, ``StopAcquisition()``;
  ``GetData(numberOfScans, destinationBuffer, destinationBufferLength)``: blocks until that many scans have arrived,
  then fills the ``bytearray`` with little-endian float32, scan after scan (one float per acquired channel);
  EEG in µV (with the DC offset the Unicorn records), accelerometer in g, gyroscope in °/s, battery in %, the
  sample counter (1, 2, 3 … ; a gap = samples lost over Bluetooth), validation indicator;
* ``SetDigitalOutputs`` / ``GetDigitalOutputs`` (8 outputs; the Unicorn has no trigger *input*).

Simulation controls (not in the real API) live in ``SIM``: the headsets around, Bluetooth latency, the sample
clock's drift, the participant's brain (``SIM.brain.stimulus(t, label)``, ``SIM.brain.faults``), ``SIM.drop()``
(the Bluetooth link breaks: ``GetData`` raises), ``SIM.lose(n)`` (n samples lost). ``EDGE_FAKE_UNICORN`` (JSON)
configures it in a subprocess, e.g. ``{"devices": ["UN-2021.01.01"], "drift_ppm": 50}``.
"""

from __future__ import annotations

import json
import os
import random
import struct
import threading
import time
from typing import Any

try:
    from . import eeg_sim          # imported as fakes.UnicornPy
except ImportError:                # imported as UnicornPy (tests/fakes on sys.path), like the real module
    import eeg_sim                 # type: ignore[no-redef]

__version__ = "1.18 (EDGE test fake)"

# ---------------------------------------------------------------- constants (unicorn.h)
SamplingRate = 250
SerialLengthMax = 14
DeviceVersionLengthMax = 6
FirmwareVersionLengthMax = 12
StringLengthMax = 255
EEGChannelsCount = 8
AccelerometerChannelsCount = 3
GyroscopeChannelsCount = 3
TotalChannelsCount = 17
EEGConfigIndex = 0
AccelerometerConfigIndex = 8
GyroscopeConfigIndex = 11
BatteryConfigIndex = 14
CounterConfigIndex = 15
ValidationConfigIndex = 16
NumberOfDigitalOutputs = 8
ErrorSuccess = 0
ErrorInvalidParameter = 1
ErrorBluetoothInitFailed = 2
ErrorBluetoothSocketFailed = 3
ErrorOpenDeviceFailed = 4
ErrorInvalidConfiguration = 5
ErrorBufferOverflow = 6
ErrorBufferUnderflow = 7
ErrorOperationNotAllowed = 8
ErrorConnectionProblem = 9
ErrorUnsupportedDevice = 10
ErrorInvalidHandle = 0xFFFFFFFE
ErrorGeneralError = 0xFFFFFFFF

CHANNEL_NAMES = ([f"EEG {i}" for i in range(1, 9)] + ["Accelerometer X", "Accelerometer Y", "Accelerometer Z",
                 "Gyroscope X", "Gyroscope Y", "Gyroscope Z", "Battery Level", "Counter", "Validation Indicator"])
CHANNEL_UNITS = ["µV"] * 8 + ["g"] * 3 + ["°/s"] * 3 + ["%", "", ""]
CHANNEL_RANGES = [(-750000.0, 750000.0)] * 8 + [(-8.0, 8.0)] * 3 + [(-1000.0, 1000.0)] * 3 + [(0.0, 100.0),
                                                                                              (0.0, 4294967295.0),
                                                                                              (0.0, 1.0)]


class DeviceException(Exception):
    """What the Unicorn API raises; ``args[0]`` is the error text."""

    def __init__(self, message: str, code: int = ErrorGeneralError):
        super().__init__(message)
        self.code = code


class AmplifierChannel:
    def __init__(self, name: str, unit: str, rng: tuple[float, float], enabled: bool = True):
        self.Name, self.Unit, self.Range, self.Enabled = name, unit, list(rng), enabled


class AmplifierConfiguration:
    def __init__(self) -> None:
        self.Channels = [AmplifierChannel(n, u, r) for n, u, r in zip(CHANNEL_NAMES, CHANNEL_UNITS, CHANNEL_RANGES)]


class DeviceInformation:
    def __init__(self, serial: str) -> None:
        self.NumberOfEegChannels = EEGChannelsCount
        self.Serial = serial
        self.FirmwareVersion = "1.18.00"
        self.DeviceVersion = "1.3"
        self.PcbVersion = [1, 3, 0, 0]
        self.EnclosureVersion = [1, 0, 0, 0]


# ---------------------------------------------------------------- simulation state
class _Sim:
    def __init__(self) -> None:
        self.reset()

    def reset(self, **cfg: Any) -> None:
        env = {}
        try:
            env = json.loads(os.environ.get("EDGE_FAKE_UNICORN") or "{}")
        except ValueError:
            env = {}
        cfg = {**env, **cfg}
        self.paired: list[str] = list(cfg.get("devices", ["UN-2019.05.08"]))
        self.unpaired: list[str] = list(cfg.get("unpaired", []))
        self.drift_ppm = float(cfg.get("drift_ppm", 80.0))
        self.bt_latency = float(cfg.get("bt_latency", 0.012))     # seconds between a sample and its arrival
        self.bt_jitter = float(cfg.get("bt_jitter", 0.006))
        self.battery = float(cfg.get("battery", 92.0))
        self.connected = True
        self.lost_pending = 0
        self.open: dict[str, "Unicorn"] = {}
        self.brain = eeg_sim.Brain([f"EEG {i}" for i in range(1, 9)], seed=int(cfg.get("seed", 3)),
                                   noise_uv=float(cfg.get("noise_uv", 5.0)))
        self.labels = list(cfg.get("labels", []))       # which scalp site each EEG channel is on (for the ERP)
        if self.labels:
            self.brain = eeg_sim.Brain(self.labels, seed=int(cfg.get("seed", 3)), noise_uv=float(cfg.get("noise_uv", 5.0)))
        for k, v in (cfg.get("faults") or {}).items():
            self.brain.faults[self._ch(k)] = v

    def _ch(self, name: str) -> str:
        if name in self.brain.channels:
            return name
        if name.startswith("EEG ") and self.labels:
            return self.labels[int(name.split()[1]) - 1]
        return name

    def drop(self) -> None:
        """The Bluetooth link breaks (out of range, battery empty, headset switched off)."""
        self.connected = False

    def restore(self) -> None:
        self.connected = True

    def lose(self, n: int) -> None:
        """The next ``n`` samples never arrive (the counter jumps)."""
        self.lost_pending += int(n)


SIM = _Sim()


def GetApiVersion() -> float:
    return 1.18


def GetAvailableDevices(onlyPaired: bool) -> list[str]:
    if not isinstance(onlyPaired, bool):
        raise DeviceException("onlyPaired must be a bool", ErrorInvalidParameter)
    return list(SIM.paired) if onlyPaired else list(SIM.paired) + list(SIM.unpaired)


class Unicorn:
    def __init__(self, serial: str) -> None:
        if serial not in SIM.paired:
            raise DeviceException(f"The device {serial} could not be opened.", ErrorOpenDeviceFailed)
        if serial in SIM.open:
            raise DeviceException("The device is already in use.", ErrorOpenDeviceFailed)
        self._serial = serial
        self._cfg = AmplifierConfiguration()
        self._acq = False
        self._test = False
        self._outputs = 0
        self._rng = random.Random(7)
        SIM.open[serial] = self

    def __del__(self) -> None:
        SIM.open.pop(getattr(self, "_serial", None), None)

    # -------------------------------------------------------- configuration
    def GetConfiguration(self) -> AmplifierConfiguration:
        cfg = AmplifierConfiguration()
        for a, b in zip(cfg.Channels, self._cfg.Channels):
            a.Enabled = b.Enabled
        return cfg

    def SetConfiguration(self, configuration: AmplifierConfiguration) -> None:
        if self._acq:
            raise DeviceException("The operation is not allowed during acquisition.", ErrorOperationNotAllowed)
        if len(configuration.Channels) != TotalChannelsCount:
            raise DeviceException("The configuration is invalid.", ErrorInvalidConfiguration)
        self._cfg = configuration

    def _enabled(self) -> list[int]:
        return [i for i, c in enumerate(self._cfg.Channels) if c.Enabled]

    def GetNumberOfAcquiredChannels(self) -> int:
        return len(self._enabled())

    def GetChannelIndex(self, name: str) -> int:
        idx = [self._cfg.Channels[i].Name for i in self._enabled()]
        if name not in idx:
            raise DeviceException(f"The channel {name} is not acquired.", ErrorInvalidParameter)
        return idx.index(name)

    def GetDeviceInformation(self) -> DeviceInformation:
        return DeviceInformation(self._serial)

    def SetDigitalOutputs(self, digitalOutputs: int) -> None:
        self._outputs = int(digitalOutputs) & 0xFF

    def GetDigitalOutputs(self) -> int:
        return self._outputs

    # -------------------------------------------------------- acquisition
    def StartAcquisition(self, testSignalEnabled: bool) -> None:
        if self._acq:
            raise DeviceException("The acquisition is already running.", ErrorOperationNotAllowed)
        if not SIM.connected:
            raise DeviceException("A connection problem occurred.", ErrorConnectionProblem)
        self._acq, self._test = True, bool(testSignalEnabled)
        self._clock = eeg_sim.SampleClock(SamplingRate, SIM.drift_ppm)
        self._k = 0              # next sample index
        self._counter = 1        # the Unicorn's sample counter, starting at 1

    def StopAcquisition(self) -> None:
        if not self._acq:
            raise DeviceException("The acquisition is not running.", ErrorOperationNotAllowed)
        self._acq = False

    def GetData(self, numberOfScans: int, destinationBuffer: bytearray, destinationBufferLength: int) -> None:
        if not self._acq:
            raise DeviceException("The acquisition is not running.", ErrorOperationNotAllowed)
        chans = self._enabled()
        n = int(numberOfScans)
        if n <= 0 or destinationBufferLength < n * len(chans) * 4 or len(destinationBuffer) < n * len(chans) * 4:
            raise DeviceException("The destination buffer is too small.", ErrorInvalidParameter)
        out = []
        while len(out) < n:
            if SIM.lost_pending:
                SIM.lost_pending -= 1
                self._k += 1
                self._counter += 1
                continue
            t_sample = self._clock.master_time(self._k)
            ready = t_sample + SIM.bt_latency + self._rng.random() * SIM.bt_jitter
            while True:            # block until the sample has come over Bluetooth
                if not SIM.connected:
                    time.sleep(0.2)          # the API gives up after a while
                    raise DeviceException("A connection problem occurred.", ErrorConnectionProblem)
                wait = ready - eeg_sim.now()
                if wait <= 0:
                    break
                time.sleep(min(wait, 0.005))
            eeg = SIM.brain.sample(t_sample, self._test)
            r = self._rng
            row = eeg + [r.gauss(0, 0.01), r.gauss(0.97, 0.01), r.gauss(-0.28, 0.01),
                         r.gauss(0, 0.3), r.gauss(0, 0.3), r.gauss(0, 0.3),
                         SIM.battery, float(self._counter), 1.0]
            out.append([row[i] for i in chans])
            self._k += 1
            self._counter += 1
        flat = [v for row in out for v in row]
        struct.pack_into(f"<{len(flat)}f", destinationBuffer, 0, *flat)


_lock = threading.Lock()
