"""g.tec EEG: Unicorn Hybrid Black, g.USBamp, g.HIamp, g.Nautilus.

Three ways in, chosen with ``mode``:

* ``unicorn``: the Unicorn Hybrid Black directly, over Bluetooth, through g.tec's Unicorn Python API
  (``UnicornPy``, part of the Unicorn Suite Hybrid Black). What the API gives, per g.tec's ``unicorn.h`` and the
  Unicorn Python example: 250 Hz, 17 channels per scan in this order: EEG 1-8 (µV), Accelerometer X/Y/Z (g),
  Gyroscope X/Y/Z (°/s), Battery Level (%), Counter (1, 2, 3 …), Validation Indicator. EDGE records them as three
  streams: ``eeg`` (8 channels), ``motion`` (6) and ``status`` (3), and takes each sample's time from the counter,
  so samples lost over Bluetooth leave a gap instead of shifting everything after them.
  The Unicorn has no trigger input: event times come from EDGE's own clock (events.jsonl), aligned with the EEG.
* ``gds``: g.USBamp / g.HIamp / g.Nautilus through g.NEEDaccess and its Python wrapper ``pygds`` (installed with
  g.NEEDaccess; the ``pygds`` on PyPI is an unrelated Neo4j library). The sampling rate is checked against what the
  amplifier offers; impedances can be measured before recording; the amplifier's digital inputs can be recorded as
  a ``trigger`` channel, and with ``trigger: serial`` (or ``parallel``) EDGE sends each marker's code into them
  through a trigger box, so the codes are in the EEG file, sample-exact.
* ``lsl`` (default): a stream from g.tec's LSL apps (Unicorn LSL, g.NEEDaccess LSL). Unicorn LSL streams carry no
  channel labels: EDGE recognises them (250 Hz, 17 or 8 channels, a Unicorn serial) and names the channels.
"""

from __future__ import annotations

import re
import struct
from typing import Any

from ..events import Marker
from . import register
from .base import Device, DeviceError
from .lsl import LSLInlet

UNICORN_SRATE = 250.0
UNICORN_EEG = [f"EEG {i}" for i in range(1, 9)]
UNICORN_MOTION = ["Accelerometer X", "Accelerometer Y", "Accelerometer Z", "Gyroscope X", "Gyroscope Y", "Gyroscope Z"]
UNICORN_STATUS = ["Battery Level", "Counter", "Validation Indicator"]
UNICORN_ALL = UNICORN_EEG + UNICORN_MOTION + UNICORN_STATUS
UNICORN_UNITS = ["µV"] * 8 + ["g"] * 3 + ["°/s"] * 3 + ["%", "", ""]
# the electrode positions of the Unicorn Hybrid Black cap (Unicorn user manual), for channel_names: standard
UNICORN_POSITIONS = ["Fz", "C3", "Cz", "C4", "Pz", "PO7", "Oz", "PO8"]
UNICORN_SERIAL = re.compile(r"\bUN-\d{4}\.\d{2}\.\d{2}\b")
GDS_MODELS = {1: "g.USBamp", 2: "g.HIamp", 3: "g.Nautilus"}
UNICORN_NO_IMPEDANCE = ("not measured by the Unicorn (its API has no impedance function): judge the contact by the "
                        "signal (noise, 50/60 Hz, flat), as the Unicorn Suite's signal check does")

UNICORN_INSTALL = (
    "UnicornPy is part of g.tec's Unicorn Suite Hybrid Black (Windows; not on PyPI): install the Unicorn Suite, then "
    "make its Python API importable by the Python that runs EDGE: the Suite puts it in your Documents folder "
    "(gtec\\Unicorn Suite\\Hybrid Black\\Unicorn Python\\Lib, holding UnicornPy and Unicorn.dll); copy those files "
    "into that Python's site-packages, or add the folder to PYTHONPATH. Use a Python version the Suite's API was built "
    "for (see its readme). Pair the headset first in Windows Settings > Bluetooth (it shows up as its serial, "
    "UN-…), or use mode lsl with the Unicorn LSL app instead")
PYGDS_INSTALL = (
    "pygds is installed with g.tec's g.NEEDaccess (Windows; licensed with the amplifier): run the g.NEEDaccess "
    "installer, then install the Python wrapper that comes with it (the Python folder of the g.NEEDaccess "
    "installation: python -m pip install <that folder>). Do NOT run 'pip install pygds': the package of that name "
    "on PyPI is an unrelated Neo4j library. Or use mode lsl with g.NEEDaccess' LSL app instead")
LSL_INSTALL = "pip install pylsl  (or: pip install \"edge-experiments[lsl]\")"


def _unicorn_module():
    try:
        import UnicornPy  # type: ignore
    except ImportError as e:
        raise DeviceError(f"UnicornPy (g.tec's Unicorn Python API) is not installed: {UNICORN_INSTALL}") from e
    return UnicornPy


def _pygds_module():
    try:
        import pygds  # type: ignore
    except ImportError as e:
        raise DeviceError(f"pygds (g.tec's g.NEEDaccess Python wrapper) is not installed: {PYGDS_INSTALL}") from e
    if not hasattr(pygds, "ConnectedDevices"):
        raise DeviceError("the 'pygds' installed here is not g.tec's (it has no ConnectedDevices; probably the Neo4j "
                          f"library of the same name from PyPI): pip uninstall pygds, then {PYGDS_INSTALL}")
    return pygds


def _sdk_problem(mode: str) -> tuple[str, str] | None:
    """(what is missing, how to install it) for this mode on this computer, or None when it can run here."""
    import importlib.util
    try:
        if mode == "unicorn" and importlib.util.find_spec("UnicornPy") is None:
            return "UnicornPy (g.tec's Unicorn Python API) is not installed", UNICORN_INSTALL
        if mode == "gds":
            if importlib.util.find_spec("pygds") is None:
                return "pygds (g.tec's g.NEEDaccess Python wrapper) is not installed", PYGDS_INSTALL
        if mode == "lsl" and importlib.util.find_spec("pylsl") is None:
            return "pylsl (Lab Streaming Layer) is not installed", LSL_INSTALL
    except (ImportError, ValueError):
        return None
    return None


def _norm_unit(u: str) -> str:
    u = (u or "").strip()
    return {"uV": "µV", "microvolts": "µV", "deg/s": "°/s", "dps": "°/s"}.get(u, u)


@register
class GTec(Device):
    type_name = "gtec"
    description = "g.tec EEG (Unicorn, g.USBamp, g.HIamp, g.Nautilus): UnicornPy, g.NEEDaccess or LSL."
    capabilities = {"stream", "markers"}
    options_schema = {
        "mode": {"type": "choice", "choices": ["lsl", "unicorn", "gds"], "default": "lsl",
                 "help": "unicorn: a Unicorn over Bluetooth (UnicornPy); gds: g.USBamp/g.HIamp/g.Nautilus "
                         "(g.NEEDaccess); lsl: a g.tec LSL app"},
        "serial": {"type": "str", "default": "", "help": "the amplifier's serial (UN-2019.05.08, UB-2014.05.01 …); "
                                                         "empty = the first one found"},
        "channel_names": {"type": "list", "default": [],
                          "help": "names for the EEG channels in order (e.g. the electrode sites); empty = the "
                                  "amplifier's own. 'standard' = the Unicorn cap's sites Fz C3 Cz C4 Pz PO7 Oz PO8"},
        "lsl_name": {"type": "str", "default": "", "help": "LSL stream name (mode lsl); Unicorn LSL names it after "
                                                           "the headset's serial unless you typed a name"},
        "lsl_type": {"type": "str", "default": "", "help": "LSL stream type (mode lsl); empty = an EEG stream or a "
                                                           "Unicorn LSL 'Data' stream"},
        "test_signal": {"type": "bool", "default": False,
                        "help": "unicorn: record the headset's internal test signal instead of EEG (to check the "
                                "connection without electrodes)"},
        "srate": {"type": "float", "default": 0,
                  "help": "gds: sampling rate in Hz (0 = the lowest the amplifier offers at or above 250 Hz: 256 on "
                          "g.USBamp / g.HIamp, 250 on g.Nautilus)"},
        "scans_per_read": {"type": "int", "default": 0,
                           "help": "scans fetched per read (0 = 5 on the Unicorn = 20 ms; the amplifier's "
                                   "recommended number on g.NEEDaccess)"},
        "trigger_input": {"type": "bool", "default": True,
                          "help": "gds: record the amplifier's digital inputs as a 'trigger' channel"},
        "impedance_at_start": {"type": "bool", "default": False,
                               "help": "gds: measure electrode impedances when connecting (before recording starts); "
                                       "shown on the Run page and in Test the device"},
        "trigger": {"type": "choice", "choices": ["none", "serial", "parallel"], "default": "none",
                    "help": "gds: send each marker's code into the amplifier's digital inputs through a serial "
                            "trigger box or a parallel port (the Unicorn has no trigger input)"},
        "port": {"type": "str", "default": "", "help": "serial port of the trigger box, or the parallel port address"},
        "baudrate": {"type": "int", "default": 115200},
        "pulse_ms": {"type": "float", "default": 10.0, "help": "trigger pulse width (at least 2 samples)"},
        "trigger_bits": {"type": "int", "default": 8, "help": "digital input lines the amplifier reads (codes are "
                                                              "cut to this many bits)"},
        "code_map": {"type": "dict", "default": {}, "help": "label -> code for markers without a code"},
        "latency": {"type": "float", "default": 0.0,
                    "help": "a known delay (s) between a sample and its arrival (Bluetooth / USB), subtracted"},
    }

    # ------------------------------------------------------------ what it records
    @classmethod
    def planned_streams(cls, options=None):
        o = cls.resolve_options(options or {})
        mode = o.get("mode")
        names = cls._eeg_names(o, UNICORN_EEG if mode == "unicorn" else None)
        if mode == "unicorn":
            return [{"name": "eeg", "kind": "EEG", "channels": names, "srate": UNICORN_SRATE,
                     "what": "8 EEG channels (µV) from the Unicorn"},
                    {"name": "motion", "kind": "Motion", "channels": UNICORN_MOTION, "srate": UNICORN_SRATE,
                     "what": "the headset's accelerometer (g) and gyroscope (°/s)"},
                    {"name": "status", "kind": "Status", "channels": UNICORN_STATUS, "srate": UNICORN_SRATE,
                     "what": "battery level (%), sample counter and validation indicator"}]
        if mode == "gds":
            srate = float(o.get("srate") or 0) or None
            return [{"name": "eeg", "kind": "EEG", "channels": None, "srate": srate,
                     "what": "the amplifier's EEG channels (µV)" + (" and its digital inputs (trigger)"
                                                                   if o.get("trigger_input") else "")}]
        return [{"name": "eeg", "kind": "EEG", "channels": None, "srate": None,
                 "what": "the EEG channels the g.tec LSL app sends (via LSL)"}]

    @classmethod
    def records_note(cls, options=None):
        o = cls.resolve_options(options or {})
        if o.get("mode") == "gds" and o.get("trigger") in ("serial", "parallel"):
            return ("sends event codes (TTL) into the amplifier's digital inputs, recorded in its trigger channel; "
                    "EDGE also logs every marker in events.jsonl")
        return "event times are in events.jsonl, on the same clock as the EEG (no trigger cable needed)"

    @staticmethod
    def _eeg_names(o: dict[str, Any], default: list[str] | None) -> list[str] | None:
        names = o.get("channel_names") or []
        if names == "standard" or names == ["standard"]:
            return list(UNICORN_POSITIONS)
        if isinstance(names, str):
            names = [n.strip() for n in names.split(",") if n.strip()]
        if not names:
            return list(default) if default else None
        out = [str(n) for n in names]
        if default and len(out) < len(default):
            out += default[len(out):]
        return out[:len(default)] if default else out

    # ------------------------------------------------------------ checks before running
    @classmethod
    def software_problem(cls, options=None) -> tuple[str, str] | None:
        o = cls.resolve_options(options or {})
        p = _sdk_problem(str(o.get("mode")))
        if p is None and o.get("mode") == "gds" and o.get("trigger") == "serial":
            import importlib.util
            if importlib.util.find_spec("serial") is None:
                return "pyserial (for the trigger box) is not installed", "pip install pyserial"
        return p

    @classmethod
    def validate_options(cls, spec, exp) -> list:
        from ..model import Issue
        where = f"devices.{spec.id}"
        o = cls.resolve_options(getattr(spec, "options", None) or {})
        out = []
        mode = o.get("mode")
        if mode not in ("lsl", "unicorn", "gds"):
            return [Issue("error", where, f"unknown g.tec mode '{mode}'", hint="unicorn, gds or lsl")]
        prob = cls.software_problem(o)
        if prob:
            out.append(Issue("warning", where, f"device '{spec.id}' can't connect on this computer: {prob[0]}",
                             hint=prob[1] + ". Test runs simulate it meanwhile"))
        if mode == "unicorn" and o.get("trigger") not in (None, "", "none"):
            out.append(Issue("error", f"{where}.trigger", "the Unicorn has no trigger input, so trigger codes can't "
                             "reach it", hint="remove trigger: event times are in events.jsonl on the EEG's clock; "
                                              "for codes in the EEG file use a g.NEEDaccess amplifier"))
        names = o.get("channel_names")
        if mode == "unicorn" and isinstance(names, list) and len(names) > 8 and names != ["standard"]:
            out.append(Issue("warning", f"{where}.channel_names", f"the Unicorn has 8 EEG channels; "
                             f"{len(names) - 8} name(s) too many"))
        if mode == "gds":
            sr = float(o.get("srate") or 0)
            known = {32, 64, 128, 256, 512, 600, 1200, 2400, 4800, 9600, 19200, 38400, 250, 500}
            if sr and int(sr) not in known:
                out.append(Issue("warning", f"{where}.srate", f"g.tec amplifiers don't sample at {sr:g} Hz",
                                 hint="g.USBamp / g.HIamp: 256, 512, 600, 1200 …; g.Nautilus: 250 or 500"))
            if o.get("trigger") in ("serial", "parallel"):
                rate = sr or 250.0
                if float(o.get("pulse_ms") or 0) < 2000.0 / rate:
                    out.append(Issue("warning", f"{where}.pulse_ms", f"a {o.get('pulse_ms')} ms pulse is shorter than "
                                     f"2 samples at {rate:g} Hz: the amplifier can miss codes",
                                     hint=f"use at least {2000.0 / rate:.0f} ms"))
                if not o.get("trigger_input"):
                    out.append(Issue("info", f"{where}.trigger_input", "codes are sent into the amplifier but its "
                                     "digital inputs are not recorded", hint="set trigger_input: true"))
                out += _code_fit_issues(exp, o, where, int(o.get("trigger_bits") or 8), "the amplifier")
        return out

    # ------------------------------------------------------------ connect
    def connect(self) -> None:
        mode = self.options["mode"]
        self.lost: str | None = None
        self.lost_samples = 0
        self.trigger_out: Device | None = None
        self.takes_markers = False
        if mode == "lsl":
            self._connect_lsl()
        elif mode == "unicorn":
            self._connect_unicorn()
        elif mode == "gds":
            self._connect_gds()
        else:
            raise DeviceError(f"unknown g.tec mode '{mode}' (use unicorn, gds or lsl)")
        self.connected = True

    # ------------------------------------------------------------ LSL
    def _connect_lsl(self) -> None:
        o = self.options
        opts: dict[str, Any] = {"name": o["lsl_name"], "stream_type": o["lsl_type"], "latency": o.get("latency") or 0.0}
        if not o["lsl_name"] and not o["lsl_type"]:
            opts["predicate"] = "type='EEG' or (type='Data' and starts-with(source_id,'UN-'))"
        self._impl = LSLInlet(self.id, opts, clock=self.clock)
        self._impl._sinks = self._sinks
        self._impl.session = self.session
        self._impl.errors = self.errors          # its messages (stream stopped / came back) are this device's
        self._impl._qbuf = self._qbuf           # the signal-quality buffer is the inlet's
        try:
            self._impl.connect()
        except DeviceError as e:
            what = o["lsl_name"] or o["lsl_type"] or "an EEG stream (or a Unicorn LSL 'Data' stream)"
            raise DeviceError(f"{e}. Start g.tec's LSL app (Unicorn LSL: open the headset, then Start) and check the "
                              f"stream name: EDGE looked for {what}") from e
        self.streams = self._impl.streams
        self.n_samples = self._impl.n_samples
        self.latest = self._impl.latest
        info = self.streams[self._impl.stream_name]
        src = str(info.meta.get("source_id") or "")
        unlabelled = all(re.fullmatch(r"ch\d+", c) for c in info.channels)
        self.unicorn_lsl = bool(unlabelled and float(info.srate or 0) == UNICORN_SRATE and len(info.channels) in (8, 17)
                                and (UNICORN_SERIAL.search(src) or UNICORN_SERIAL.search(self._impl.stream_name)))
        if self.unicorn_lsl:      # Unicorn LSL sends no channel description: name them as the API does
            n = len(info.channels)
            eeg = self._eeg_names(o, UNICORN_EEG) or UNICORN_EEG
            info.channels = (eeg + UNICORN_ALL[8:])[:n]
            info.units = UNICORN_UNITS[:n]
            info.kind = "EEG"
            info.meta["serial"] = UNICORN_SERIAL.search(src or self._impl.stream_name).group(0)

    # ------------------------------------------------------------ Unicorn
    def _connect_unicorn(self) -> None:
        up = _unicorn_module()
        self._up = up
        try:
            paired = list(up.GetAvailableDevices(True))
        except Exception as e:
            raise DeviceError(f"the Unicorn API could not list the paired headsets ({e}): is this computer's "
                              "Bluetooth switched on?") from e
        want = str(self.options["serial"] or "").strip()
        if not paired:
            raise DeviceError("no Unicorn is paired with this computer: switch the headset on (its LED blinks), pair "
                              "it in Windows Settings > Bluetooth (it shows up as its serial, UN-…), then try again")
        if want and want not in paired:
            raise DeviceError(f"the Unicorn {want} is not paired with this computer (paired: {', '.join(paired)}): "
                              "pair it in Windows Settings > Bluetooth, or correct the serial")
        serial = want or paired[0]
        try:
            self.dev = up.Unicorn(serial)
        except Exception as e:
            raise DeviceError(f"cannot connect to the Unicorn {serial} ({e}): is it switched on, charged and within a "
                              "few metres, and is no other program (Unicorn Recorder, Unicorn LSL) connected "
                              "to it?") from e
        self.serial = serial
        cfg = self.dev.GetConfiguration()
        chans = [c for c in cfg.Channels if c.Enabled]
        names = [str(c.Name) for c in chans]
        units = [_norm_unit(str(getattr(c, "Unit", "") or "")) for c in chans]
        self._nch = int(self.dev.GetNumberOfAcquiredChannels())
        if self._nch != len(names):
            names, units = UNICORN_ALL[:self._nch], UNICORN_UNITS[:self._nch]
        self._idx = {"eeg": [i for i, n in enumerate(names) if n.startswith("EEG")],
                     "motion": [i for i, n in enumerate(names) if n.startswith(("Accelerometer", "Gyroscope"))],
                     "status": [i for i, n in enumerate(names) if n in UNICORN_STATUS]}
        self._counter_i = names.index("Counter") if "Counter" in names else None
        self._battery_i = names.index("Battery Level") if "Battery Level" in names else None
        eeg_names = self._eeg_names(self.options, [names[i] for i in self._idx["eeg"]]) or []
        try:
            di = self.dev.GetDeviceInformation()
            self.firmware = str(getattr(di, "FirmwareVersion", "") or "")
        except Exception:
            self.firmware = ""
        srate = float(getattr(up, "SamplingRate", UNICORN_SRATE))
        self.add_stream("eeg", eeg_names, srate, "EEG", units=[units[i] or "µV" for i in self._idx["eeg"]],
                        serial=serial)
        if self._idx["motion"]:
            self.add_stream("motion", [names[i] for i in self._idx["motion"]], srate, "Motion",
                            units=[units[i] for i in self._idx["motion"]])
        if self._idx["status"]:
            self.add_stream("status", [names[i] for i in self._idx["status"]], srate, "Status",
                            units=[units[i] for i in self._idx["status"]])
        self.battery: float | None = None

    def _read_unicorn(self) -> None:
        scans = int(self.options["scans_per_read"] or 5)
        nch = self._nch
        buf = bytearray(scans * nch * 4)
        srate = float(getattr(self._up, "SamplingRate", UNICORN_SRATE))
        lat = float(self.options.get("latency") or 0.0)
        ci, bi = self._counter_i, self._battery_i
        idx = self._idx
        last_counter = None
        k = 0
        unpack = struct.Struct(f"<{scans * nch}f").unpack
        while not self.should_stop:
            try:
                self.dev.GetData(scans, buf, len(buf))
            except Exception as e:
                if not self.should_stop:
                    self._on_lost(f"{type(e).__name__}: {e}")
                return
            arrival = self.clock() - lat
            vals = unpack(buf)
            for s in range(scans):
                row = vals[s * nch:(s + 1) * nch]
                if ci is not None:
                    c = int(row[ci])
                    if last_counter is not None and c > last_counter + 1:
                        self.lost_samples += c - last_counter - 1
                    last_counter = c
                    t_dev = (c - 1) / srate
                else:
                    t_dev = k / srate
                k += 1
                self.emit("eeg", t_dev, [row[i] for i in idx["eeg"]], arrival=arrival)
                if idx["motion"]:
                    self.emit("motion", t_dev, [row[i] for i in idx["motion"]], arrival=arrival, sync=False)
                if idx["status"]:
                    self.emit("status", t_dev, [row[i] for i in idx["status"]], arrival=arrival, sync=False)
            if bi is not None:
                self.battery = float(vals[(scans - 1) * nch + bi])

    # ------------------------------------------------------------ g.NEEDaccess
    def _connect_gds(self) -> None:
        pygds = _pygds_module()
        self._pygds = pygds
        try:
            found = list(pygds.ConnectedDevices())
        except Exception as e:
            raise DeviceError(f"g.NEEDaccess did not answer ({e}): is the g.NEEDaccess server running (Windows "
                              "service 'GDS Server')?") from e
        if not found:
            raise DeviceError("g.NEEDaccess finds no g.tec amplifier: is it switched on and connected (USB, or the "
                              "g.Nautilus base station), and its driver installed?")
        want = str(self.options["serial"] or "").strip()
        serials = [str(f[0]) for f in found]
        if want and want not in serials:
            raise DeviceError(f"no g.tec amplifier with serial {want} (connected: {', '.join(serials)})")
        pick = found[serials.index(want)] if want else next((f for f in found if not (len(f) > 2 and f[2])), found[0])
        serial = str(pick[0])
        if len(pick) > 2 and pick[2]:
            raise DeviceError(f"the g.tec amplifier {serial} is in use by another program (g.Recorder, Simulink, an "
                              "LSL app): close it first")
        try:
            self.dev = pygds.GDS(gds_device=serial)
        except TypeError:
            self.dev = pygds.GDS(serial)
        except Exception as e:
            raise DeviceError(f"cannot connect to the g.tec amplifier {serial} ({e})") from e
        self.serial = serial
        self.model = GDS_MODELS.get(int(getattr(self.dev, "DeviceType", 0) or 0), "g.tec amplifier")
        try:
            rates = {int(r): int(n) for r, n in dict(self.dev.GetSupportedSamplingRates()[0]).items()}
        except Exception:
            rates = {}
        want_rate = int(float(self.options["srate"] or 0))
        if not want_rate:
            want_rate = min((r for r in rates if r >= 250), default=int(getattr(self.dev, "SamplingRate", 256) or 256))
        if rates and want_rate not in rates:
            raise DeviceError(f"the {self.model} can't sample at {want_rate} Hz; it offers "
                              f"{', '.join(f'{r} Hz' for r in sorted(rates))}: set srate to one of them")
        self.dev.SamplingRate = want_rate
        self.dev.NumberOfScans = int(self.options["scans_per_read"] or rates.get(want_rate) or 8)
        for ch in getattr(self.dev, "Channels", []) or []:
            ch.Acquire = True
        self._trig_on = False
        if self.options.get("trigger_input"):
            if hasattr(self.dev, "Trigger"):              # g.USBamp: the digital inputs as an extra last channel
                self.dev.Trigger = True
                self._trig_on = True
            else:
                self.trigger_note = (f"the {self.model}'s digital inputs are not recorded by this driver yet "
                                     "(verified only for g.USBamp's Trigger setting): event times are in events.jsonl")
        try:
            self.dev.SetConfiguration()
        except Exception as e:
            raise DeviceError(f"the {self.model} refused the configuration ({e})") from e
        try:
            names = [str(n) for n in self.dev.GetChannelNames()[0]]
        except Exception:
            names = [f"ch{i + 1}" for i in range(len(getattr(self.dev, "Channels", []) or []) or 16)]
        names = self._eeg_names(self.options, names) or names
        units = ["µV"] * len(names)
        if self._trig_on:
            names, units = names + ["trigger"], units + ["code"]
        self.srate = float(want_rate)
        self.add_stream("eeg", names, self.srate, "EEG", units=units, serial=serial, model=self.model)
        self._connect_trigger(self.srate)
        if self.options.get("impedance_at_start"):
            self.measure_impedance()

    def _connect_trigger(self, srate: float) -> None:
        kind = self.options.get("trigger") or "none"
        if kind in ("", "none"):
            return
        from .triggers import ttl_output
        pulse = float(self.options["pulse_ms"])
        try:
            self.trigger_out = ttl_output(self, kind, port=str(self.options["port"] or ""),
                                          baudrate=int(self.options["baudrate"]), pulse_ms=pulse,
                                          gap_ms=max(1.0, 2000.0 / srate))
        except DeviceError as e:
            raise DeviceError(f"the trigger output into the {self.model} could not be opened: {e}") from e
        self.takes_markers = True

    def measure_impedance(self) -> dict[str, float] | None:
        """g.NEEDaccess (gds) only, and only while not recording: ask the amplifier for every electrode's
        impedance (pygds ``GetImpedance``, Ohm) and keep it for ``impedance()`` (kΩ)."""
        if self.options["mode"] != "gds" or self.recording or not hasattr(self, "dev"):
            return None
        try:
            raw = self.dev.GetImpedance()
        except Exception as e:
            self._imp_error = f"the amplifier did not report impedances ({type(e).__name__}: {e})"
            return None
        while isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], (list, tuple)):
            raw = raw[0]                       # one list per amplifier: the first one's
        names = [c for c in self.streams["eeg"].channels if c != "trigger"] if "eeg" in self.streams else []
        vals = [float(v) for v in (raw or [])]
        self._imp = {n: round(v / 1000.0, 1) for n, v in zip(names, vals)}      # pygds reports Ω
        return self._imp

    def impedance(self) -> dict[str, float] | None:
        if self.options["mode"] == "lsl" and hasattr(self, "_impl"):
            return self._impl.impedance()
        return getattr(self, "_imp", None)

    def impedance_note(self) -> str:
        mode = self.options["mode"]
        if mode == "lsl" and hasattr(self, "_impl"):
            if getattr(self, "unicorn_lsl", False):
                return UNICORN_NO_IMPEDANCE
            return self._impl.impedance_note()
        if mode == "unicorn":
            return UNICORN_NO_IMPEDANCE
        if getattr(self, "_imp_error", ""):
            return self._imp_error
        return "measured only before recording: set impedance_at_start, or use Test the device"

    def _read_gds(self) -> None:
        srate = self.srate
        lat = float(self.options.get("latency") or 0.0)
        state = {"k": 0}

        def more(samples) -> bool:
            arrival = self.clock() - lat
            for row in samples:
                self.emit("eeg", state["k"] / srate, [float(v) for v in row], arrival=arrival)
                state["k"] += 1
            return not self.should_stop

        try:
            self.dev.GetData(int(self.dev.NumberOfScans), more=more)
        except Exception as e:
            if not self.should_stop:
                self._on_lost(f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------ markers
    def send_marker(self, marker: Marker) -> None:
        if self.trigger_out is None:
            return
        from .triggers import resolve_code
        code = resolve_code(marker, self.options.get("code_map") or {})
        if code is None:
            return
        bits = int(self.options.get("trigger_bits") or 8)
        self.trigger_out.pulser.send(code & ((1 << bits) - 1))

    # ------------------------------------------------------------ a lost connection
    def _on_lost(self, reason: str) -> None:
        t0 = getattr(self.session, "t_session_start", None) if self.session is not None else None
        when = f" {self.clock() - t0:.1f} s into the recording" if t0 is not None else ""
        n = self.n_samples.get("eeg", 0)
        if self.options["mode"] == "unicorn":
            batt = f" (battery {self.battery:.0f} % at the last sample)" if getattr(self, "battery", None) is not None else ""
            self.lost = (f"the Bluetooth connection to the Unicorn {self.serial} was lost{when} ({reason}); the {n} EEG "
                         f"samples recorded until then are kept. Keep the headset within a few metres of the "
                         f"computer's Bluetooth adapter with nothing in between, check its battery{batt}, and "
                         "start a new session to record again")
        else:
            self.lost = (f"the connection to the {self.model} {self.serial} was lost{when} ({reason}); the {n} EEG "
                         "samples recorded until then are kept. Check the USB cable (or the g.Nautilus' radio link "
                         "and battery) and the g.NEEDaccess server, then start a new session to record again")
        self.errors.append(self.lost)
        if self.session is not None:
            try:
                self.session.log(f"[edge] WARNING {self.id}: {self.lost}")
            except Exception:
                pass

    # ------------------------------------------------------------ signal quality
    def quality(self) -> dict[str, Any]:
        q = super().quality()
        out = {k: v for k, v in q.items() if k not in ("motion", "status")}
        for v in out.values():
            if not isinstance(v, dict):
                continue
            if getattr(self, "battery", None) is not None:
                v["battery_pct"] = round(self.battery, 0)
            if self.lost_samples:
                v["lost_samples"] = self.lost_samples
            if getattr(self, "lost", None):
                v["status"] = "bad"
                v.setdefault("reasons", []).insert(0, "connection lost")
            if self.options.get("test_signal") and self.options["mode"] == "unicorn":
                v.setdefault("reasons", []).insert(0, "test signal (not EEG)")
        if self.options["mode"] == "lsl" and getattr(self, "unicorn_lsl", False):
            for name, v in out.items():
                bi = self.streams[name].channels.index("Battery Level") if "Battery Level" in self.streams[name].channels else None
                rows = self.recent(name)
                if bi is not None and rows:
                    v["battery_pct"] = round(float(rows[-1][bi]), 0)
        return out

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        mode = self.options["mode"]
        if mode == "lsl":
            self._impl.start()
        elif mode == "unicorn":
            try:
                self.dev.StartAcquisition(bool(self.options.get("test_signal")))
            except Exception as e:
                raise DeviceError(f"the Unicorn {self.serial} did not start ({e}): is it still switched on and in "
                                  "reach?") from e
            self.spawn(self._read_unicorn)
        else:
            self.spawn(self._read_gds)
        self.recording = True

    def stop(self) -> None:
        if not self.recording:
            return
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2)
        if self.options["mode"] == "unicorn" and not self.lost:
            try:
                self.dev.StopAcquisition()
            except Exception:
                pass
        self.recording = False
        notes = []
        if self.lost_samples:
            notes.append(f"{self.id}: {self.lost_samples} samples were lost over Bluetooth (the Unicorn's counter "
                         "jumped): the recording has a gap there, the samples after it keep their right times")
        from .triggers import collision_note
        c = collision_note(self.id, self.trigger_out, f"the {getattr(self, 'model', 'amplifier')}",
                           getattr(self, "srate", None))
        if c:
            notes.append(c)
        for msg in notes:
            if self.session is not None:
                try:
                    self.session.log(f"[edge] WARNING {msg}")
                    self.session.warnings.append(msg)
                except Exception:
                    pass

    def close(self) -> None:
        mode = self.options["mode"]
        if mode == "lsl" and hasattr(self, "_impl"):
            self._impl.close()
        super().close()
        if self.trigger_out is not None:
            try:
                self.trigger_out.close()
            except Exception:
                pass
        if mode == "gds" and hasattr(self, "dev"):
            try:
                self.dev.Close()
            except Exception:
                pass
        if mode == "unicorn" and hasattr(self, "dev"):
            self.dev = None           # the Unicorn API closes the device when its object goes

    def finalize_clock(self):
        if self.options["mode"] == "lsl":
            return self.clock_model  # already master-aligned by LSL
        return super().finalize_clock()

    def info(self) -> dict[str, Any]:
        mode = self.options["mode"]
        out: dict[str, Any] = {"mode": mode}
        if mode == "unicorn" and hasattr(self, "serial"):
            out.update(model="Unicorn Hybrid Black", serial=self.serial, srate=UNICORN_SRATE)
            if getattr(self, "firmware", ""):
                out["firmware"] = self.firmware
            if getattr(self, "battery", None) is not None:
                out["battery_pct"] = round(self.battery)
            if self.options.get("test_signal"):
                out["test_signal"] = True
        elif mode == "gds" and hasattr(self, "serial"):
            out.update(model=self.model, serial=self.serial, srate=self.srate,
                       trigger_channel=bool(getattr(self, "_trig_on", False)))
            if self.trigger_out is not None:
                out["trigger"] = self.options["trigger"]
        elif mode == "lsl" and hasattr(self, "_impl"):
            out["stream"] = self._impl.stream_name
            if getattr(self, "unicorn_lsl", False):
                out["unicorn_lsl"] = True
        if getattr(self, "lost_samples", 0):
            out["lost_samples"] = self.lost_samples
        return out


def _code_fit_issues(exp, o: dict[str, Any], where: str, bits: int, receiver: str) -> list:
    """Warnings for marker codes that don't fit the receiver's trigger lines."""
    from ..model import Issue
    try:
        from .adapters import _experiment_codes
        codes = _experiment_codes(exp, o.get("code_map") or {})
    except Exception:
        return []
    limit = (1 << bits) - 1
    big = sorted(c for c in codes if c > limit or c < 0)
    if not big:
        return []
    return [Issue("warning", where, f"codes {', '.join(map(str, big[:6]))} don't fit in {bits} trigger lines (max "
                  f"{limit}); {receiver} would read {', '.join(str(c & limit) for c in big[:6])}",
                  hint=f"use codes 1–{limit} (settings.markers.codes or the marker's code)")]
