"""A stand-in for g.tec's "Unicorn LSL" app (Unicorn Suite / github.com/unicorn-bi/Unicorn-Suite-Hybrid-Black,
``Unicorn .NET API/UnicornLSL/MainUI.cs``), using the fake UnicornPy for the data and real pylsl for the stream.

As the app does it:

* "send all signals in one stream" (the default here): one outlet named after the stream-name box, which the app
  fills with the device serial when it is empty; type ``Data``; ``GetNumberOfAcquiredChannels()`` (17) channels;
  ``Unicorn.SamplingRate`` (250); ``cf_float32``; source id = the serial; **no channel description** (no labels,
  no units);
* "send each signal in one stream": ``<name>_EEG`` (type EEG, 8), ``_ACC`` (ACC, 3), ``_GYR`` (GYR, 3), ``_CNT``,
  ``_BAT``, ``_VALID`` (1 each). (The app copies scan index 14 into ``_CNT`` and 15 into ``_BAT``, although the API
  puts the battery at 14 and the counter at 15: the two are swapped in its split streams.)
* FrameLength 1: every scan is pushed as soon as ``GetData`` returns it, so its LSL time stamp is the moment it
  arrived over Bluetooth, not when it was sampled.
"""

from __future__ import annotations

import struct
import threading
from typing import Any


class FakeUnicornLSL:
    def __init__(self, unicorn_module: Any, serial: str | None = None, stream_name: str = "", split: bool = False):
        import pylsl
        up = unicorn_module
        self.up = up
        serial = serial or up.GetAvailableDevices(True)[0]
        self.dev = up.Unicorn(serial)
        name = stream_name or serial
        n = self.dev.GetNumberOfAcquiredChannels()
        self.n = n
        self.split = split
        if not split:
            self.outlets = [pylsl.StreamOutlet(pylsl.StreamInfo(name, "Data", n, up.SamplingRate, pylsl.cf_float32, serial))]
        else:
            spec = [("_EEG", "EEG", 8), ("_ACC", "ACC", 3), ("_GYR", "GYR", 3), ("_CNT", "CNT", 1), ("_BAT", "BAT", 1),
                    ("_VALID", "VALID", 1)]
            self.outlets = [pylsl.StreamOutlet(pylsl.StreamInfo(name + s, t, c, up.SamplingRate, pylsl.cf_float32, serial))
                            for s, t, c in spec]
        self._stop = threading.Event()
        self.error: str | None = None
        self.dev.StartAcquisition(False)
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        buf = bytearray(self.n * 4)
        try:
            while not self._stop.is_set():
                self.dev.GetData(1, buf, len(buf))
                v = list(struct.unpack(f"<{self.n}f", buf))
                if not self.split:
                    self.outlets[0].push_sample(v)
                else:
                    parts = [v[0:8], v[8:11], v[11:14], [v[14]], [v[15]], [v[16]]]     # as MainUI.cs slices them
                    for o, p in zip(self.outlets, parts):
                        o.push_sample(p)
        except Exception as e:          # the app shows an error box and stops sending
            self.error = str(e)

    def close(self) -> None:
        self._stop.set()
        self._t.join(timeout=2)
        if self.dev is not None:
            try:
                self.dev.StopAcquisition()
            except Exception:
                pass
            self.up.SIM.open.pop(self.dev._serial, None)      # closing the app releases the headset
            self.dev = None
        self.outlets = []
