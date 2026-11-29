# Devices and synchronization

## How synchronization works

1. **One master clock.** Every EDGE timestamp is on a single monotonic clock. When pylsl is
   installed that clock *is* `pylsl.local_clock()`, so EDGE times are directly comparable with
   every LSL stream on the machine.
2. **Flip-locked markers.** A component's `marker:` is sent right after the flip that shows the
   component, carrying the measured flip time. Every device with `markers: true` receives it:
   TTL lines go high, LSL gets a sample stamped with the flip time, Gazepoint stores it in
   `USER_DATA`, and Tobii tags the next gaze sample. `events.jsonl` keeps the flip time and the
   delivery time per device.
3. **Per-device clock models.** Devices that timestamp samples on their own clock get a model
   `master = offset + slope × device_time`, fitted during the session:
   * *round trip* (Tobii): the clock of the samples' `system_time_stamp` is queried repeatedly
     (`get_system_time_stamp()`, at the start, every few seconds and at the end), the fastest probes
     are kept, and drift is fitted;
   * *arrival envelope* (Gazepoint's `TIME_TICK`, sample-counter amps): the lower envelope of arrival
     time minus device time estimates the offset, and a line through the envelope gives drift;
   * *LSL*: LSL's own clock synchronization (`proc_clocksync | proc_dejitter`) puts samples on the
     master clock directly.
4. **Aligned files.** `streams/<device>.<stream>.csv` holds `time` (aligned master time),
   `device_time` and `arrival_time`, so you can always redo the alignment.
5. **Verification.** `edge report` compares each device's trigger channel against the event log
   and reports matched/missing markers and alignment error, plus gaps and effective sample rates.
6. **External recordings.** `edge align session_dir events.csv` matches TTL codes recorded by an
   external system (BioLab, AcqKnowledge, BrainVision Recorder …) to the session's events,
   tolerating missing or extra events, and fits a drift-aware mapping (`alignment.json`).

The best practice for a lab is still a **hardware loopback** at least once per setup: a photodiode
on the screen and the TTL line into the same amplifier. That measures the true display latency, which
software can't observe.

## Drivers

Run `edge devices` to see availability on your machine and `edge devices --json` for every option.

### Eye trackers: what works, in short

| | Tobii Pro — `tobii` | Gazepoint — `gazepoint` |
|---|---|---|
| Trackers | Tobii Pro **Spectrum, Fusion, Nano, Spark** (Tobii Pro SDK 2.x). Discontinued Pro X3-120, X2-60/30, TX300, T60XL, T60/T120, X60/X120 only with an older SDK (1.x). | **GP3, GP3 HD** (and HD+) |
| Not supported | **Consumer trackers — Tobii Eye Tracker 4C, 5 and 5L — and Tobii Pro Glasses 2/3 and VR headsets are not supported by the Tobii Pro SDK, so EDGE can't use them.** The Pro SDK doesn't even see them. | — |
| You need | `pip install tobii-research` (or `pip install edge-experiments[tobii]`), **64-bit Python 3.10**: the current release (2.1) only has packages for Python 3.10, on Windows 10/11, Ubuntu 22.04 (with `avahi-daemon` running) and macOS 13/14. On another Python version `pip` says *No matching distribution found*. Tobii Pro Eye Tracker Manager (free) to set up the screen and test the tracker. | **Gazepoint Control** running (it comes with the tracker; it is the server EDGE talks to). No SDK, no extra Python package. |
| Rates | 60–1200 Hz, depending on the model (Spark and Nano 60 Hz, Fusion 60/120/250 Hz, Spectrum up to 1200 Hz) | 60 Hz (GP3), 150 Hz (GP3 HD) |
| Calibration | drawn by EDGE in the experiment window | Gazepoint Control's own calibration window |
| Markers | written into the next gaze sample (`marker` column) | written into Gazepoint's own data too (`USER` column) |

Both report gaze as a fraction of the **whole screen**: run the experiment **full screen** on the monitor the
tracker is set up for (`settings.window.fullscreen: true`), or gaze positions won't match what is drawn.
When a session starts in a window, EDGE says so in the log and in the session's warnings.

### Tobii Pro — `tobii`

**Setup**

1. Install the tracker's driver / runtime and **Tobii Pro Eye Tracker Manager**; in Eye Tracker Manager, set up
   the display (screen size and position relative to the tracker) and check the tracker sees your eyes. Close
   Eye Tracker Manager before the session (only one program can calibrate at a time).
2. Use Python 3.10 (64-bit) for EDGE and `pip install tobii-research`.
3. `edge test-device study.yaml eyetracker` (or **Test this device**): it should say
   `connected — model: Tobii Pro …, frequency: …` and `stream gaze: 600/s (nominal 600)`.

```yaml
settings: {window: {fullscreen: true, monitor: {width_cm: 53, distance_cm: 65}}}
devices:
  - id: eyetracker
    type: tobii
    calibrate: true           # calibrate before the first screen
    options:
      frequency: 600          # one the model offers; empty = the tracker's current setting
      # serial: TPSP1-010109144931   # with more than one tracker; or address: tobii-prp://…
      # license_file: my.lic         # trackers that need a license for the data EDGE uses
      # eye: average                 # left | right | average: which eye drives gaze items
      # external_signal: true        # Spectrum / Fusion: also record the TTL sync input
```

**What is recorded** (`streams/eyetracker.gaze.csv`, one row per sample): `device_time_stamp` (tracker clock, µs),
`system_time_stamp` (this computer's clock, µs), `left_x/left_y` and `right_x/right_y` (fraction of the screen
from its top-left corner), `left_valid`/`right_valid`, pupil diameter per eye in mm with its validity, eye
distance (`left_origin_z`, mm), and `marker`. `streams/eyetracker.time_sync.csv` keeps the SDK's own clock
synchronization packets, for redoing the alignment later.

**Calibration.** `calibrate: true` on the device, or a **Calibrate** item where you want it (e.g. between
blocks). EDGE shows a shrinking dot at each point (5 by default: centre and the four corners at 10 %; change
with `calibration_points: [[0.5, 0.5], …]`), collects data with one retry per point (as Tobii recommends),
then computes and applies the calibration. Esc stops it. The result (per point: samples used and error in px
and degrees) is saved under `calibrations` in `session.json`, and the session log says how it went:

* `eyetracker calibration: ok (5 of 5 points, mean error 0.42°)`
* `eyetracker calibration: poor (4 of 5 points, mean error 1.9°): recalibrate …` — some points had no usable
  data, or the mean error is above 1.5°. It becomes a warning of the session (shown with the results).
* `partial … only one eye calibrated` — Tobii could only calibrate the left or the right eye.
* `failed … no usable calibration` — nothing could be computed; the tracker keeps its previous calibration.

The **Calibrate** item has the outputs `result` (ok, poor, partial, failed, aborted) and `mean_error` (degrees),
so the flow can repeat a calibration until it is good (works the same with Gazepoint):

```yaml
routines:
  calibration: {components: [{id: cal, type: calibrate}]}
flow:
  - loop: calibrating
    repeats: 3                       # at most 3 tries
    stop_if: "$cal.result == 'ok'"
    children: [calibration]
  - …
```

Degrees use `settings.window.monitor` (width and viewing distance): set them for your screen.

**Accuracy.** Tobii specifies about 0.3–0.5° for its current Pro trackers under ideal conditions; real
participants are usually worse, especially at the screen corners, with glasses, or when they move.

**Timing.** The SDK maps the tracker's clock onto this computer's clock itself (with drift compensation); EDGE
then maps that onto its master clock with round-trip probes of `get_system_time_stamp()`, repeated every few
seconds, and fits drift. The aligned `time` column is when the eye was sampled, not when the data arrived.
The gaze callback only stores the sample, so 1200 Hz doesn't slow the frame loop.

**Troubleshooting**

| message | what to do |
|---|---|
| `Tobii Pro SDK not installed: pip install tobii-research; … only installs on 64-bit Python 3.10` | install it in a Python 3.10 environment and run EDGE from there |
| `no Tobii Pro eye tracker found …` | check the USB / network cable and power; open Eye Tracker Manager to see whether the tracker is found; consumer trackers (Eye Tracker 4C / 5 / 5L) are never found — they aren't supported by the Pro SDK |
| `no Tobii eye tracker with serial … (found: …)` | the `serial` option doesn't match; use one of the serials listed |
| `the Tobii Pro Spark can't sample at 120 Hz; it offers 60 Hz` | choose one of the listed frequencies |
| `the Tobii eye tracker rejected the license (license_invalid_serial_number)` / `… needs a license: set license_file` | use the license file for this tracker's serial number (from Tobii) |
| `could not start calibrating …; is Eye Tracker Manager or another program calibrating this tracker?` | close Eye Tracker Manager (or the other program) and run the calibration again |
| `the Tobii eye tracker's connection was lost 12.3 s into the recording; the … gaze samples recorded until then are kept …` | the session goes on; check the cable and power. If the tracker comes back, recording continues by itself (`… came back …`), with a gap in the data |
| `the Tobii SDK's buffer overflowed …: some samples were lost` | the computer was too busy: close other programs, or lower the frequency |

*Status: verified against a protocol-exact simulator of the Tobii Pro SDK's Python module (tobii_research 2.1:
same names, constants and data dictionaries, 60–1200 Hz) in `tests/test_eyetrackers_e2e.py`; not yet run on a
physical Tobii tracker.*

### Gazepoint — `gazepoint`

**Setup**

1. Plug in the tracker (USB 3) and start **Gazepoint Control**; position the participant until both eyes are
   tracked (the eye image shows green). Leave Gazepoint Control running for the whole session: it is the
   server EDGE talks to (Open Gaze API, TCP port 4242). Gazepoint Analysis is not needed.
2. Nothing to install in Python. If Gazepoint Control runs on another computer, set `host` to its address and
   allow port 4242 in that computer's firewall.
3. `edge test-device study.yaml eyetracker` (or **Test this device**): it should say
   `connected — … product: GP3HD …`, `stream gaze: 150/s (nominal 150)` and `the test marker came back`.

```yaml
settings: {window: {fullscreen: true, monitor: {width_cm: 53, distance_cm: 65}}}
devices:
  - id: eyetracker
    type: gazepoint
    calibrate: true
    options:
      calibration_points: 9      # 5 or 9
      # gaze_source: BPOG        # BPOG (average of both eyes) or FPOG (fixation filter) for gaze items
      # host: 127.0.0.1          # Gazepoint Control on another computer: its address
      # calibration_point_time: 1.5   # seconds per point (Gazepoint's own setting otherwise)
```

**What is recorded** (`streams/eyetracker.gaze.csv`, one row per Gazepoint record): `CNT`, `TIME`, `TIME_TICK`;
fixation (`FPOGX/Y`, start, duration, id, valid), left eye (`LPOGX/Y/V`), right eye (`RPOGX/Y/V`) and best
(`BPOGX/Y/V`, the average of the valid eyes) point of gaze — fractions of the screen from its top-left corner;
pupils in the camera image (`LPD/RPD` in camera pixels, with scale and validity), eye positions in metres
(`LEYEX…`, `LPUPILD`), pupil diameter in mm (`LPMM/RPMM`, when your Gazepoint Control version offers it),
cursor, and `USER` (markers). Fields your Gazepoint Control doesn't offer stay empty (`edge test-device` lists them
under `not_available`).

**Markers** go into Gazepoint's `USER_DATA` field, so they are in Gazepoint's own records (and in any recording
Gazepoint Analysis makes) as well as in EDGE's events. EDGE empties the field again as soon as a record carried
the marker, so a marker marks the records where it happened, and two identical markers in a row stay two.
`USER_DATA` holds one value: two markers sent before the next record (e.g. a picture's onset and a gaze area
entered at the same flip) arrive together as `box_on|roi.enter`, like Tobii's `marker` column.

**Calibration** uses Gazepoint Control's own calibration window on the participant's screen with EDGE's 5 or 9
points (`calibration_points`). When it ends, EDGE asks for Gazepoint's summary (average error, valid points)
and reports, as for Tobii: `eyetracker calibration: ok (9 of 9 points, mean error 0.6°)`, or `poor (7 of 9
points …): recalibrate …`, or `failed … no usable calibration`, or `timeout_or_aborted` (no result within
`calibration_timeout`, 60 s, or Esc). Poor and failed calibrations become warnings of the session. Gazepoint
Control's window covers the experiment while it runs; Esc works when EDGE's window has the keyboard focus.

**Accuracy.** Gazepoint specifies about 0.5–1° for the GP3 / GP3 HD under good conditions.

**Timing.** EDGE uses Gazepoint's `TIME_TICK` (the CPU tick counter of the computer running Gazepoint Control,
divided by `TIME_TICK_FREQUENCY`) as the device clock, because `TIME` restarts at every calibration; without
`TIME_TICK` it uses `TIME` and joins it up across calibrations. The device clock is aligned to the master clock
from the arrival times of the records (lower envelope, with drift).

**Troubleshooting**

| message | what to do |
|---|---|
| `cannot reach Gazepoint Control at 127.0.0.1:4242 (…). Is Gazepoint Control running …?` | start Gazepoint Control (and, on another computer, check `host` and the firewall) |
| `something at …:4242 accepted the connection but does not answer like Gazepoint Control` | another program uses the port: check `port` |
| `Gazepoint Control refused ENABLE_SEND_POG_BEST …` | a very old Gazepoint Control: update it |
| `the connection to Gazepoint Control was lost 12.3 s into the recording (…); the … gaze samples recorded until then are kept, later markers are only in events.jsonl` | the session goes on without gaze; check that Gazepoint Control is still running and the USB cable is in. Gaze items stop reacting (no stale positions) |
| `eyetracker calibration: poor …` / `failed …` | reposition the participant (60–65 cm, eyes centred in Gazepoint Control's eye image), check lighting and glasses, calibrate again |

*Status: verified against a protocol-exact simulator of Gazepoint Control's Open Gaze API v2.0 server
(`tests/fakes/gazepoint_server.py`, following Gazepoint's API document, including records split across TCP
reads and the document's own CAL examples); not yet run on a physical GP3 / GP3 HD.*

### EEG and physiology: g.tec and MindWare, in short

| | g.tec Unicorn — `gtec`, `mode: unicorn` | g.tec g.USBamp / g.HIamp / g.Nautilus — `gtec`, `mode: gds` | MindWare BioLab — `mindware` |
|---|---|---|---|
| Hardware | **Unicorn Hybrid Black** (8 EEG channels, Bluetooth) | **g.USBamp, g.HIamp, g.Nautilus** through g.NEEDaccess | **BioNex** (ECG, impedance cardiography, skin conductance / GSC, respiration, EMG modules) and MindWare Mobile, recorded by **BioLab** |
| You need | the **Unicorn Suite Hybrid Black** (Windows) and its Python API, **UnicornPy** (not on PyPI); the headset paired in Windows Bluetooth settings | **g.NEEDaccess** (licensed with the amplifier) and the **pygds** wrapper that comes with it — *not* `pip install pygds`, which is an unrelated Neo4j library | BioLab on the acquisition computer; for TTL codes a USB trigger box (`pip install pyserial`) or a parallel port wired into the BioNex **Digital I/O**; for network events BioLab 3.3 or later |
| Rates | 250 Hz (fixed) | g.USBamp / g.HIamp 256, 512, 600, 1200 … Hz; g.Nautilus 250 or 500 Hz | BioLab's sample rate (500 Hz for network devices; set `srate` to it) |
| Markers | no trigger input: event times come from EDGE's own clock (events.jsonl), aligned with the EEG | codes into the amplifier's digital inputs through a trigger box (`trigger: serial`), recorded in its `trigger` channel | codes 1–255 into the Digital I/O (Summary event mode), sample-exact; or UDP network events (a few ms late) |
| Impedance | not measured by the Unicorn: the quality grid judges contact from the signal | measured before recording (`impedance_at_start`, **Test this device**) | — |
| Without the SDK | **mode lsl** with g.tec's *Unicorn LSL* app | **mode lsl** with g.NEEDaccess' LSL app | — |

Every way of connecting has a **"connect it" preset** in the builder's **Add device** dialog (EEG / physiology):
*g.tec Unicorn*, *g.tec g.USBamp / g.HIamp / g.Nautilus (g.NEEDaccess)*, *g.tec amplifier via LSL*, *MindWare
BioLab (markers via trigger box)*, *MindWare BioLab (network events, UDP)* and *MindWare via LSL*, with the options
filled in. When the computer lacks the SDK, the experiment's checks (and `edge check`) say exactly what to install;
test runs simulate the device meanwhile.

### g.tec — `gtec`

**Unicorn Hybrid Black, directly (`mode: unicorn`)**

1. Install the **Unicorn Suite Hybrid Black**. Switch the headset on (its LED blinks) and pair it in Windows
   Settings > Bluetooth: it shows up as its serial, `UN-…`.
2. Make **UnicornPy** importable by the Python that runs EDGE. It is not on PyPI: the Suite installs it in your
   Documents folder (`gtec\Unicorn Suite\Hybrid Black\Unicorn Python\Lib`, with `UnicornPy` and `Unicorn.dll`;
   the folder name may differ between Suite versions). Copy those files into that Python's `site-packages`, or
   add the folder to `PYTHONPATH`, and use a Python version the Suite's API was built for (see its readme).
3. Close Unicorn Recorder and Unicorn LSL (only one program can be connected to the headset).
4. `edge test-device study.yaml eeg` (or **Test this device**): it should say `connected — … model: Unicorn Hybrid
   Black, serial: UN-…`, `stream eeg: 250/s (nominal 250), 8 channels`, the battery level and the signal quality
   of every electrode.

```yaml
devices:
  - id: eeg
    type: gtec
    options:
      mode: unicorn
      channel_names: [standard]     # the cap's sites: Fz C3 Cz C4 Pz PO7 Oz PO8 (or your own 8 names)
      # serial: UN-2019.05.08       # with more than one headset paired; empty = the first
      # test_signal: true           # the headset's internal test signal instead of EEG (no electrodes needed)
```

**What is recorded** — the Unicorn API gives 17 values per scan (g.tec's `unicorn.h`; the same order as Unicorn
Recorder's CSV). EDGE keeps them as three streams at 250 Hz:

* `streams/eeg.eeg.csv`: `EEG 1` … `EEG 8` (or your `channel_names`), µV. The Unicorn records DC-coupled: expect an
  offset of a few mV per channel; baseline correction (epochs) and the quality grid remove it;
* `streams/eeg.motion.csv`: `Accelerometer X/Y/Z` (g) and `Gyroscope X/Y/Z` (°/s) — head movement, for artefacts;
* `streams/eeg.status.csv`: `Battery Level` (%), `Counter` (1, 2, 3 …: the headset's sample number) and
  `Validation Indicator`.

Each sample's device time comes from the `Counter`, so samples lost over Bluetooth leave a gap of the right length
instead of shifting the rest; the session says how many were lost.

**Markers.** The Unicorn has no trigger input (its 8 digital lines are outputs). EDGE logs every marker in
`events.jsonl` on its master clock, and the EEG is on the same clock, so epochs and ERPs need no trigger channel
(`edge analyze` / `epochs`). A `trigger` option on a Unicorn is an error in the experiment's checks.

**Unicorn through Unicorn LSL (`mode: lsl`)** — g.tec's *Unicorn LSL* app (part of the Suite; source on g.tec's
GitHub) streams the headset over LSL. Choose **send all signals in one stream**: one stream named after the
headset's serial (or what you typed), type `Data`, 17 channels, 250 Hz. The app sends no channel names; EDGE
recognises the stream (250 Hz, 17 or 8 channels, a Unicorn serial) and names them as the API does, with units, so
the quality grid and epochs only use the 8 EEG channels. In *send each signal in one stream* mode EDGE records the
`…_EEG` stream (8 channels) only; that mode also swaps the battery and counter values between its `_CNT` and `_BAT`
streams (a slip in the app's source), so prefer the single stream.

```yaml
  - id: eeg
    type: gtec
    options: {mode: lsl, channel_names: [standard], latency: 0.015}
    # lsl_name: UN-2019.05.08 / lsl_type: Data: empty = any EEG stream or a Unicorn 'Data' stream
```

Unicorn LSL stamps each scan when it arrives over Bluetooth, not when it was measured: `latency` (seconds) takes
that delay off the time stamps. Measure it once (e.g. a light sensor on a flash, `timing_test` template) — without
it, ERP latencies come out a Bluetooth delay late (typically 10–30 ms).

**g.USBamp / g.HIamp / g.Nautilus (`mode: gds`)**

1. Install **g.NEEDaccess** (the g.NEEDaccess server runs as a Windows service) and the **pygds** Python wrapper
   that comes with it (in its Python folder: `python -m pip install <that folder>`). Do **not** `pip install pygds`
   — the PyPI package of that name is an unrelated Neo4j library; EDGE recognises it and says so.
2. Connect the amplifier (USB; for g.Nautilus the base station) and close g.Recorder or any other program using it.
3. For markers: wire a USB trigger box (or a parallel port) into the amplifier's digital trigger inputs.
4. `edge test-device study.yaml eeg`: `model: g.USBamp …`, `stream eeg: 256/s (nominal 256), 17 channels`, the
   impedance and signal quality of each electrode and, with a trigger box, `the test marker came back after … ms`.

```yaml
settings: {markers: {codes: {standard: 1, deviant: 2, response: 10}}}
devices:
  - id: eeg
    type: gtec
    options:
      mode: gds
      srate: 512                # one the amplifier offers; 0 = 256 (g.USBamp/g.HIamp) or 250 (g.Nautilus)
      impedance_at_start: true  # measure impedances before recording (kΩ, on the Run page)
      trigger_input: true       # record the digital inputs as a 'trigger' channel
      trigger: serial           # send each marker's code into them through a trigger box …
      port: COM4                # … on this port (or trigger: parallel, port: 0x378)
      pulse_ms: 10
      # serial: UB-2014.05.01   # with more than one amplifier; channel_names: [Fz, Cz, …] to rename
```

**What is recorded** — `streams/eeg.eeg.csv`: every channel in µV, named as g.NEEDaccess names them (or your
`channel_names`), plus `trigger` (the digital input value) when `trigger_input` is on. The sampling rate is checked
against what the amplifier offers (`the g.Nautilus can't sample at 256 Hz; it offers 250 Hz, 500 Hz`).
The `trigger` channel is known to work through pygds' `Trigger` setting of the g.USBamp; on g.HIamp and
g.Nautilus EDGE does not switch the digital inputs on yet and says so (`… not recorded by this driver yet`): their
markers are in `events.jsonl` on the EEG's clock (as with the Unicorn), which is enough for epochs and ERPs.

**Impedance** — g.NEEDaccess measures impedance only while not acquiring: with `impedance_at_start: true` EDGE
measures it right after connecting, and **Test this device** always does. The values (pygds reports Ω; EDGE shows
kΩ) appear per electrode in the experimenter console's channel grid next to the live quality: below 10 kΩ good,
10–25 kΩ check, above 25 kΩ bad (`quality` thresholds; see *Signal quality and impedance*).

**Timing and marker accuracy.** In `unicorn` and `gds` modes the amplifier's sample clock is aligned to EDGE's master
clock from the samples' arrival times (lower envelope with drift: a crystal that runs 100–300 ppm fast or slow is
fitted), so the aligned `time` is when the sample was measured, plus any fixed transport delay you give as
`latency`. A code sent through the trigger box reaches the amplifier within about a millisecond (USB) and is in
the first sample after that: at 256 Hz up to 4 ms later. The pulse lasts `pulse_ms` (10 ms; at least 2 samples —
the checks warn about shorter pulses). Two markers closer together than `pulse_ms` (e.g. two at the same screen
flip) would merge into one code on the lines; EDGE then cuts the first pulse short and resets the lines for two
samples before the next code, so the amplifier sees both, each a few ms late, and the session's warnings say how
many and by how much (events.jsonl keeps their true times). Codes are cut to `trigger_bits` (8) lines.

**Troubleshooting**

| message | what to do |
|---|---|
| `UnicornPy (g.tec's Unicorn Python API) is not installed: …` | install the Unicorn Suite and copy its Python API next to EDGE's Python (above), or use `mode: lsl` with Unicorn LSL |
| `no Unicorn is paired with this computer: switch the headset on …, pair it in Windows Settings > Bluetooth` | pair it; the headset must be switched on |
| `the Unicorn UN-… is not paired with this computer (paired: …)` | correct `serial`, or pair that headset |
| `cannot connect to the Unicorn UN-… (…): is it switched on, charged and within a few metres, and is no other program (Unicorn Recorder, Unicorn LSL) connected to it?` | close the other program; charge the headset |
| `the Bluetooth connection to the Unicorn UN-… was lost 12.3 s into the recording (…); the … EEG samples recorded until then are kept …` | the session goes on without EEG; keep the headset within a few metres of the Bluetooth adapter with nothing in between, check its battery, start a new session |
| `… samples were lost over Bluetooth (the Unicorn's counter jumped)` | short gaps: move the computer's Bluetooth adapter closer (a USB extension cable helps) |
| `pygds (g.tec's g.NEEDaccess Python wrapper) is not installed` / `the 'pygds' installed here is not g.tec's (… Neo4j …)` | `pip uninstall pygds`, then install the wrapper from g.NEEDaccess |
| `g.NEEDaccess finds no g.tec amplifier` / `… did not answer: is the g.NEEDaccess server running` | switch the amplifier on, check the USB cable, start the GDS server service |
| `the g.tec amplifier … is in use by another program` | close g.Recorder, Simulink or the LSL app |
| `the g.Nautilus can't sample at 256 Hz; it offers 250 Hz, 500 Hz` | choose one of the listed rates |
| `the connection to the g.USBamp … was lost …; the … EEG samples recorded until then are kept` | check the USB cable (g.Nautilus: radio link and battery) |
| `the LSL stream 'UN-…' stopped sending 8.0 s into the recording …` / `… came back after 2.1 s` | the LSL app stopped or lost the headset; the gap is missing from the recording |
| `… N of M markers came while the previous pulse was still on …` | keep markers at least `pulse_ms` + a few ms apart, or shorten `pulse_ms` |

*Status: verified against protocol-exact simulators of the Unicorn Python API (`tests/fakes/UnicornPy.py`: the
constants, channel layout, units and 250 Hz of g.tec's `unicorn.h`, Python example and Bluetooth protocol
document), of the Unicorn LSL app (`tests/fakes/unicorn_lsl.py`, shaped as its published source) and of
g.NEEDaccess' pygds (`tests/fakes/pygds.py`), with a real serial trigger box stand-in, in
`tests/test_physio_eeg_e2e.py`; not yet run on a physical Unicorn, g.USBamp, g.HIamp or g.Nautilus. g.tec does not
publish the pygds reference online (it ships with g.NEEDaccess), so the gds mode follows the names in g.tec's pygds
demos — check `edge test-device` with your amplifier before the first study.*

### MindWare — `mindware`

BioLab records the physiology; EDGE puts its events into the BioLab file, and writes an event file for MindWare's
analysis applications.

**Setup: codes through a trigger box (sample-exact; recommended)**

1. Wire a USB trigger box (or the computer's parallel port) into the BioNex's DB-25 **Digital I/O** port (MindWare
   KB0097 shows the same wiring for a Chronos).
2. In BioLab: Configuration > Events > **Synchronous Events**, Event Mode **Summary** (the 8 lines are one event
   channel: codes 1–255, sampled with the data, saved in the MindWare file). Optionally load a *summary event file*
   there to give the codes names.
3. Start acquiring in BioLab before the EDGE session starts (or use `udp_start`, below), and stop it after.
4. `edge test-device study.yaml physio` sends code 1: it should appear in BioLab's event channel.

```yaml
settings: {markers: {codes: {baseline: 1, stressor: 2, recovery: 3}}}
devices:
  - id: physio
    type: mindware
    options:
      trigger: serial        # or parallel (port: 0x378 / /dev/parport0)
      port: COM3             # the trigger box
      srate: 500             # BioLab's sample rate: checks pulse widths, spaces close markers
      pulse_ms: 10           # at least 2 BioLab samples
```

**Setup: events over the network (UDP; BioLab 3.3+)** — when no cable is possible (e.g. MindWare Mobile over
Wi-Fi). In BioLab: Configuration > Events > **Network Events**, turn **UDP Events** on, then select a file path on
the Acquisition screen (BioLab only listens after that, on UDP port 1776; allow it in that computer's firewall).
EDGE sends each marker as `E:EDGE,<label>,0` (BioLab 3.3 User Guide, Appendix D) and checks that BioLab answers
`OK`. With `udp_start: true` EDGE also starts and stops the BioLab recording with the session (`START` / `STOP`;
BioLab's Trigger Mode must be Off), so it knows when the BioLab file starts.

```yaml
  - id: physio
    type: mindware
    options: {trigger: udp, host: 192.168.1.20, udp_start: true}   # host: the BioLab computer
    # event_source: EDGE (BioLab groups events by it), udp_value: label | code
```

**Live data (optional, `lsl_name` / `lsl_type`)** — MindWare does not document an LSL output. If your lab runs a
bridge that publishes BioLab's channels on LSL, EDGE records them into the session on its master clock
(`streams/physio.<stream>.csv`) and closed-loop tasks can read `$devices.physio.ECG`. Builder preset: *MindWare via
LSL* (`trigger: none, lsl_type: Physio`; set the bridge's stream name or type).

**Typical channels** (recorded by BioLab, not by EDGE): ECG (mV), impedance cardiography (Z0 in Ω and dZ/dt in Ω/s,
for PEP and stroke volume), skin conductance (GSC/EDA, µS), respiration, EMG; at the sample rate chosen in BioLab
(500 Hz is fixed for network devices).

**For MindWare's analysis applications (HRV, EDA, IMP).** After every session EDGE writes `mindware_events.txt` in
the session folder: every marker as a MindWare event file in the *relative time* format (MindWare KB0080:
tab-delimited `Event Type`, `Name`, `Time` in seconds from the start of the data file; analysis apps 3.2 and later).
`Name` is the marker's label, `Event Type` `EDGE code <n>`. Open the BioLab file in the app, then set *Event File
Path* to it and tick *Use Event File* (KB0027). Its time zero, shown in its first (`Start`) row:

1. `BioLab file start (aligned by EDGE)` — after `edge align session_folder biolab_events.txt` with the events
   exported from BioLab (*Export Events*): EDGE matches the TTL codes both recorded, fits offset and drift, and
   rewrites the file in BioLab's own time (milliseconds-exact with TTL codes);
2. `BioLab START sent by EDGE` — with `udp_start`: a few ms early (the network delay);
3. `EDGE session start (not aligned to BioLab)` — otherwise; run `edge align` before using it in the analysis apps.

`edge align` reads BioLab's exported event files directly (relative or absolute time, KB0080), as well as plain
`time,code` tables.

**Timing and marker accuracy.** TTL codes are sampled with the data: an event is in the first BioLab sample after
the code reaches the lines (USB ~1 ms, then up to one sample, 2 ms at 500 Hz). Markers closer than `pulse_ms` are
spaced by two samples so BioLab logs both (as for g.tec, above; the session warns). UDP events are only as good as
the network: MindWare measured 6 ms on average, SD 22 ms, worst 245 ms on a busy gigabit network (KB0059), and says
they are no substitute for event lines when precise timing matters; use a cable to the BioLab computer, not Wi-Fi.

**Troubleshooting**

| message | what to do |
|---|---|
| `the trigger output into the BioNex could not be opened: …` | check `port` (the message lists the serial ports) |
| `BioLab does not answer on …:1776 (UDP PING): in BioLab: Configuration > Events > Network Events, turn UDP Events on; then select a file path …` | as it says; check `host` and the BioLab computer's firewall |
| `BioLab refused N UDP command(s); first: BioLab answered 'ERROR …' to 'START'` | START only works with Trigger Mode Off and before acquisition started; events only while acquiring |
| `N of M UDP commands got no answer from BioLab` | packets lost on the network or BioLab closed: use a wired connection |
| `a 1 ms pulse is shorter than 2 samples at 1000 Hz: BioLab can miss events` | raise `pulse_ms` (or set `srate` to BioLab's real rate) |
| `codes 300 don't fit in 8 trigger lines` | use codes 1–255 |
| `MindWare live stream not found on LSL …` | start the bridge, or remove `lsl_name` / `lsl_type` |

*Status: verified against a protocol-exact simulator of BioLab 3.3 and a BioNex (`tests/fakes/biolab.py`: Summary
synchronous digital events from a real serial trigger-box stand-in, UDP events per Appendix D of the BioLab 3.3
User Guide, Export Events in MindWare's event file format) in `tests/test_physio_eeg_e2e.py`; not yet run with a
physical BioNex or BioLab. The format of BioLab's own exported event files for synchronous digital events (which
`Event Type` and `Name` it writes) is not shown in MindWare's public documents; `edge align` reads the code from the
`Name` column — check with one of your exports.*

### LSL — `lsl_markers`, `lsl_inlet`
`lsl_markers`: string marker stream (`format: label | code | json`). Set `wait_for_consumers: 10`
so the session waits until LabRecorder is connected; markers pushed before anyone listens are
lost. `lsl_inlet`: records any stream, matched by `name`, `stream_type` or `source_id`;
`gaze_channels: [x, y]` makes an LSL gaze stream usable for gaze-contingent components.
*Status: covered by integration tests against real liblsl.*

### TTL — `ttl_serial`, `parallel_port`
`ttl_serial` protocols: `byte` (Brain Products TriggerBox, Arduino/Teensy, most USB TTL boxes),
`cedrus` (StimTracker / c-pod `mh` command), `ascii`. Each code is a pulse of `pulse_ms`, reset
on a timer, so the frame loop never blocks. `code_map` maps labels to codes per device.
`gap_ms`: a marker that comes while the previous pulse is still on is queued — the pulse is cut short and the
lines reset for `gap_ms` first — so the recorder sees two events instead of one merged code (0, the default:
write it at once). `mindware` and `gtec` set it to two samples of the receiver's rate.
*Status: logic tested via `ttl_loopback`; untested on physical boxes.*

### Trigger adapters
Send the event markers into the system you record with (device type `trigger_adapter`), without working out ports, line counts and
pulse widths yourself: the same job as the cables sold as "Chronos adapters", using hardware you
may already have (a USB trigger box, a parallel port, a LabJack, or LSL). Pick `target` and EDGE
sets the connection, the number of trigger lines and the pulse width, explains the wiring, and
says where the triggers end up in that system's file:

| `target` | system | usual connection | lines |
|---|---|---|---|
| `biosemi` | BioSemi ActiveTwo (Status channel of the .bdf) | parallel (DB25→DB37), or BioSemi's USB trigger interface | 8 |
| `brainproducts` | Brain Products TriggerBox: actiCHamp, BrainAmp, LiveAmp (S 1 … S255 in .vmrk) | serial | 8 |
| `brainamp_parallel` | BrainAmp / actiCHamp from a parallel port | parallel | 8 |
| `egi` | Magstim EGI Net Amps (DIN events in Net Station) | parallel → DIN cable | 8 |
| `ant_neuro` | ANT Neuro eego | parallel | 8 |
| `nirx` | NIRx NIRSport2 / NIRScout (set `bits: 4` on old 4-line systems) | parallel, or LSL with Aurora | 8 |
| `artinis` | Artinis OxySoft (PortaSync, LabStreamer) | LSL | labels |
| `bitbrain` | Bitbrain | LSL | labels |
| `biopac` | BIOPAC MP160 / MP36 (STP digital inputs D1 … D8) | parallel | 8 |
| `adinstruments` | ADInstruments PowerLab / LabChart | one TTL line | 1 |
| `mri` | MRI scanner log, any single TTL line | serial | 1 |
| `generic` | any 8-line TTL input | serial | 8 |

```yaml
devices:
  - {id: eeg_trig, type: trigger_adapter, options: {target: biosemi, address: "0x378"}}
  - {id: nirs_trig, type: trigger_adapter, options: {target: nirx, connection: lsl}}
```

`connection` (`serial`, `parallel`, `labjack`, `lsl`) overrides the usual one; `bits` and
`pulse_ms` override the preset. **Check** warns when a marker code doesn't fit in the system's
lines ("codes 300 don't fit in 8 trigger lines; they would arrive as 44"), when a single-line
system can't tell codes apart, and when a connection is unusual for that system. In the builder,
**Devices → + → Send triggers to …** lists the systems by name and shows the wiring.
*Status: the line/pulse logic is tested with a simulated serial port and in dry runs; check the
first session on your system with `edge report` (trigger alignment per device).*

### Response boxes, TTL inputs, light sensors, voice keys
Everything a multifunction response box does, with open hardware. Each input becomes an event on
the master clock, saved to `streams/<device>.inputs.csv` (input, down/up, value) and usable as a
response by the **Button box / external input** component (`device_response`: `input`, `rt`,
`corr`, `time`, `device` columns, like a key press).

| driver | hardware |
|---|---|
| `serial_inputs` | Cedrus XID response pads (RB-x40, Lumina) and StimTracker light sensors (`protocol: cedrus`); fMRI button boxes and scanner triggers that send characters, e.g. Current Designs fORP, NNL, CRS (`ascii`); Arduino / Teensy / Black Box ToolKit boxes that send one byte with the state of 8 lines (`byte`) |
| `parallel_inputs` | buttons, a scanner trigger or a light sensor on the 5 status pins of a parallel port |
| `labjack` | LabJack U3/U6: digital inputs, analog inputs with a threshold (photodiode), and TTL markers out on EIO0-7: one box for responses *and* triggers |
| `voice_key` | a microphone (sounddevice): the onset and offset of speech, plus a loudness envelope stream |

Name the inputs with `inputs: {1: left, 2: right, 5: trigger}`. An input named `light` (or listed
in `light_inputs`) is a light sensor taped to the screen: the session report then shows the real
**display latency** (how long after EDGE's flip time the screen changed, and how much it varies)
and warns when it varies by more than 4 ms.

```yaml
devices:
  - {id: box, type: serial_inputs, options: {port: COM4, protocol: cedrus, inputs: {1: left, 2: right, 5: trigger, 8: light}}}
  - {id: mic, type: voice_key, options: {threshold_db: -30}}
routines:
  trial:
    components:
      - {id: press, type: device_response, device: box, inputs: [left, right], correct: $side,
         keys: {f: left, j: right}, duration: 2, end_routine: true}
  scanner:
    components:     # wait for the MRI trigger, then start
      - {id: ttl, type: device_response, device: box, inputs: [trigger], end_routine: true}
```

`keys` gives keyboard stand-ins: the same component works in **Try it**, when piloting without the
box, or as a backup. In dry runs the input devices are simulated: the virtual participant presses
the box's buttons and speaks into the voice key, and a simulated light sensor sees each screen
change 8 ms after the flip.

**PST Chronos itself** speaks a closed protocol that only E-Prime supports, so EDGE cannot drive
the Chronos box directly. The drivers above cover the same jobs (buttons, voice key, light sensor,
TTL in and out); the amplifier ends of the Chronos adapters are covered by `trigger_adapter`.
*Status: decoding (Cedrus packets, character and line protocols, voice and light thresholds) is
unit-tested; the drivers are untested on physical boxes.*

### Spoken answers, touchscreens and gamepads
Three more ways to answer, each an item you add to a screen from **Respond** in the builder.

**Voice recording** (`microphone`). Records the participant's voice into a WAV file, one per screen,
in the session folder: `audio/0012_naming_voice.wav` (the number is the trial row's `routine_index`,
then the screen and the item). It finds when speech started and stopped with the same detector as
the voice key, so you get the naming latency without listening to anything:

| column | what it is |
|---|---|
| `voice.file` | the recording, relative to the session folder |
| `voice.rt` | speech onset: seconds from the item's first frame until speech started (empty = nothing said) |
| `voice.offset` | when speech ended (seconds from the same start) |
| `voice.duration` | the length of the recording |
| `voice.source` | what timed the onset: `voice_key`, `recording` (the detector on the file) or `browser` (Try it) |

```yaml
routines:
  naming:
    components:
      - {id: word, type: text, text: $word, duration: 3}
      - {id: voice, type: microphone, duration: 3, stop_after_speech: true, end_routine: true,
         samplerate: 44100, channels: 1, response_marker: speech_onset}
```

It records for its duration, until the screen ends, or, with `stop_after_speech`, as soon as the
participant has spoken and then been quiet for `release_ms` (300 ms). `threshold_db` (-30), `min_ms`
(15) and `release_ms` tune the detector. With a `voice_key` device in the experiment, its onset times
the answer (`voice_key: mic` names one; empty uses the experiment's voice key if it has one) and the
microphone item still saves the recording; without one, the onset is found in the recording itself.

Recording needs two Python packages: `pip install edge-experiments[audio]` (sounddevice and numpy).
Without them a real session stops at the first recording with that message, and **Check this
computer** and the pre-flight check warn before you start. **Test runs never need them**: the
virtual participant "speaks" (a voiced sound at its response time), the item writes that simulated
recording as a real WAV file and the detector times it, so you can check file names, columns and
your analysis first. In **Try it** the browser records your microphone (it asks for permission
once) and the recording is saved in the Try it session folder (`data/dry_runs/try/…`), like the rest
of Try it's data. A sample rate the browser can't record at is replaced by the microphone's own.

**For transcription**, every session gets `audio/manifest.csv`: one row per recording with its file,
trial, trial-list values (the word to name), detected onset and empty `transcript` and `notes`
columns. For a whole study at once: `edge export data --audio-manifest` writes
`exports/audio_manifest.csv` with full paths.

**Touchscreens** (`mouse`). A tap on a touchscreen answers like a left click: clickable items,
`correct`, `rt`, `x`/`y` work the same, and `button` is `touch`. Turn it off with `touch: false`.
`swipe: [left, right]` makes a swipe the answer instead (`swipe` column: its direction; `correct`
can be a direction; RT is when the finger went down; with `clickable` the swipe must start on an
item). `swipe_distance` (0.1 = a tenth of the screen height) separates swipes from taps. A mouse
drag counts as a swipe too. `record_touches: true` saves every finger (`touches`: time, finger,
down/move/up, x, y) and `n_touches` (most fingers at once). In the experiment window touchscreens
work through the computer's own tap-to-click (Windows, macOS and Linux all send taps as clicks and
swipes as drags), so taps and swipes work but only one finger is seen; multi-touch is recorded in
Try it (the browser's touch events).

**Gamepads and joysticks** (`gamepad`). Xbox, PlayStation and Switch Pro controllers, most USB
gamepads, flight sticks. Buttons are called `a b x y lb rb lt rt back start guide ls rs` and the
d-pad `up down left right`; a joystick's buttons are `button1`, `button2` …

```yaml
      - {id: pad, type: gamepad, buttons: [lb, rb], correct: $side, end_routine: true, duration: 2}
      - {id: steer, type: gamepad, axis_threshold: 0.5, buttons: [stick_left, stick_right], track: true}
```

Columns: `button` (or the stick direction), `rt` from the item's first frame, `corr`, `time`,
`axes` (stick and trigger positions at the answer: `lx ly rx ry` from -1 to 1, up and right
positive, `lt rt` from 0 to 1), `gamepad` (its name) and, with `track: true`, `path` (time, lx, ly,
rx, ry on every frame). `axis_threshold` makes pushing a stick that far an answer (`stick_left`,
`stick_up`, `rstick_right` …); `deadzone` (0.1) treats small stick positions as 0; `gamepad: 0`
listens to the first controller only; `keys: {f: lb, j: rb}` gives keyboard stand-ins for piloting.
The experiment window uses pyglet's controller support, so no extra package is needed; the
operating system reports gamepads to EDGE once per frame, so a gamepad's RT has the resolution of
one frame (17 ms at 60 Hz), coarser than a keyboard or a response box. Try it uses the browser's
Gamepad API (press a button once so the browser lets the page see the gamepad); test runs simulate
presses and stick movements.

*Status: the simulated recording, the detector, file outputs, swipes, multi-touch and the gamepad
event mapping are tested; recording from a real microphone (sounddevice) and real gamepads in the
experiment window are untested on hardware.*

### Cameras
Film the participant's face, hands or behaviour, or a scene, in sync with the experiment: a built-in or USB webcam,
a USB capture device (an HDMI grabber for a camcorder), or a network (IP) camera.

```yaml
devices:
  - id: face
    type: camera
    options:
      device: 0                # 0 = the first camera; or its name ("Logitech C920"), /dev/video2,
                               # or a network camera: rtsp://user:password@192.168.1.20:554/stream1
      width: 1280
      height: 720
      fps: 30
      codec: auto              # auto: H.264 in .mp4 where available, else MJPEG in .avi; or h264 / mjpeg
      screens: [trial]         # film only while these screens show (leave out: the whole session)
      mirror: false            # flip left-right, like a mirror
      preview: true            # a small picture on the Run page every 2 s
      marker_overlay: false    # each marker's label in a corner of the video + a white square on its first frame
      latency: 0.0             # the camera's own delay (s), subtracted from the frame times (see below)
```

In the builder: **Add device › Camera (video)**, or plug the camera in and press **Add as camera** when EDGE
notices it (plug and play lists cameras without switching them on). **Test this device** opens the camera for 3 s
and shows a snapshot (saved as `data/device_tests/<id>_snapshot.png`), the picture size, the measured frames per
second and dropped frames; `edge test-device study.yaml face` does the same in a terminal.

**What it records** (details in [DATA.md](DATA.md#camera-recordings-video)): `video/<id>.mp4` (or `.avi`),
`video/<id>.frames.csv` with every frame's time on EDGE's master clock (the clock of trials and markers),
`video/<id>.markers.csv` with every event marker and the frame it falls on, and at the end `video/manifest.csv` and
`video/trial_frames.csv`, which says which frames belong to which screen of which trial, so you can find a trial
in the video. session.json says that video was recorded and, per camera, the frames recorded, the frame rate
measured against the one asked for, and the dropped frames; the session report has a **Cameras** section and warns
when a camera recorded much slower than asked or dropped more than 1 % of its frames.

**Installing.** EDGE reads cameras with OpenCV (`pip install edge-experiments[camera]`) or, without it, with the
FFmpeg program; writing H.264 video also uses FFmpeg (or OpenCV). One of them is needed for a real camera:

| | OpenCV | FFmpeg |
|---|---|---|
| Windows | `pip install edge-experiments[camera]` | a build from ffmpeg.org (gyan.dev or BtbN), its `bin` folder on PATH; cameras by name (DirectShow) |
| macOS | `pip install edge-experiments[camera]` | `brew install ffmpeg`; cameras by number (AVFoundation). Allow camera access for the Terminal / Python in System Settings › Privacy & Security › Camera |
| Linux | `pip install edge-experiments[camera]` | `sudo apt install ffmpeg`; cameras as /dev/video0, /dev/video2 … (v4l2). Your user needs to be in the `video` group |

`backend: opencv` or `backend: ffmpeg` picks one (default `auto`: OpenCV when installed). `EDGE_FFMPEG` points EDGE
to an ffmpeg that isn't on the PATH. Capture runs in its own thread (FFmpeg in its own process) and the video is
encoded in another thread, so the experiment's screen refreshes never wait for the camera. If the encoder can't
keep up, frames are dropped (counted, and said in the session's errors): choose a smaller size or frame rate.

**Network cameras.** Most IP cameras give an RTSP address; the manual or the camera's web page says which, for
example `rtsp://user:password@192.168.1.20:554/stream1` (many brands), `rtsp://…/Streaming/Channels/101`
(Hikvision), `rtsp://…/cam/realmonitor?channel=1&subtype=0` (Dahua), `rtsp://…/axis-media/media.amp` (Axis). An
MJPEG-over-HTTP address (`http://…/video.mjpg`) works too. RTSP is read over TCP. Passwords never appear in
session.json or the logs (shown as `•••`). Test it in VLC (Open Network Stream) first.

**Busy or missing.** When a camera can't be used the session doesn't start (a camera is `required` unless you set
`required: false`) and says why: *busy* (another program — a video call, the browser, the camera app — has it:
close that), *can't find camera 2* (with the list of the cameras this computer has), a network camera that
doesn't answer, or the operating system not allowing camera access.

**Sync accuracy and its limits.** A frame's `master_time` is the moment EDGE received it, minus `latency`. What it
doesn't include is the time between the exposure and the moment the frame reaches the computer: for USB webcams
typically 30–150 ms, fairly constant for a given camera, size and frame rate; for network cameras 100 ms to over
a second, and less constant. The exposure itself lasts up to one frame (33 ms at 30 frames/s). So:

* events in the video are placed to about one frame plus the camera's (unknown) delay;
* to measure the delay, turn on `marker_overlay`, film the screen with a flashing patch (`edge timing-test` makes
  one), and compare the frame where the patch lights up with the frame of its marker (`video/<id>.markers.csv`);
  put the difference in `latency`;
* the video file plays at its nominal frame rate. If the camera delivered fewer frames (a dark room makes many
  webcams halve their rate), the player's clock drifts from real time: use the times in `frames.csv`, or
  `trial_frames.csv`, never the player's clock, to find an event;
* a camera timestamp (`camera_time`) is kept when the backend gives one (OpenCV with some cameras); EDGE doesn't
  use it for alignment.

**File sizes (roughly, H.264).** 640 × 480 at 30 frames/s: 2–6 MB per minute; 1280 × 720: 5–15 MB per minute;
1920 × 1080: 10–30 MB per minute (more with a noisy, dark or moving picture). MJPEG is 5–10 times larger. Without
FFmpeg and OpenCV the simulated camera writes PNG frames in an AVI (lossless, large; plays in VLC).

**Privacy.** Video of participants is personal data. The Run page says before every session that video will be
recorded, session.json says it was (`video`), validation notes it when the experiment has no consent screen (add
**Surveys › Informed consent**), and support bundles never include video (nor camera snapshots). Store the
`video/` folders like other identifiable data and delete them when your ethics approval says so. A lab that never
films can turn cameras off (⋯ › Preferences › Features, or `EDGE_FEATURES=cameras=off`): then a camera device
refuses to start.

**Without a camera.** Test runs use `sim_camera`: synthetic pictures (a moving bar and a bouncing square, with the
frame time burned in) at the frame rate you asked for, on the session's clock, at most 320 × 240 so test runs stay
quick. In **Try it** nothing is filmed unless you press **Use my camera** in the Try-it bar: then the browser films
with this computer's camera (WebM) and the file is kept as `video/<id>.webm` in that try's data, with
`<id>.tryit.json`. Its timing is approximate and frames have no times, and the `screens` option isn't applied:
Try it is for checking the experiment, not for collecting data.

*Status: the simulated camera, the frame timing, dropped-frame counting, the files, the export tables, the FFmpeg
backend (with FFmpeg's test picture) and the Try-it upload are tested; OpenCV and real webcams / IP cameras are
untested on hardware.*

### Closed loop
Let another program steer a running experiment: a classifier reading EEG, a motion tracker, a robot,
a script on another computer. It sends UDP packets (JSON objects, or plain text) to the
`udp_messages` device; their fields become experiment variables, and a field called `event` (or plain
text) is an input event:

```yaml
devices:
  - {id: bci, type: udp_messages, options: {port: 5005, variables: [alpha], send_markers_to: "127.0.0.1:5006"}}
variables: {alpha: 0}                    # the value until the first message arrives
routines:
  feedback:
    rules:
      - {when: "$alpha > 0.5", do: [{set: {state: high}}, end_routine]}
    components:
      - {id: choice, type: device_response, device: bci, inputs: [left, right]}   # a decision as a response
```

```python
import json, socket                      # the other program
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.sendto(json.dumps({"alpha": 0.73, "event": "left"}).encode(), ("127.0.0.1", 5005))
```

List the fields under `variables` so Check knows them; until the first message arrives they are empty
(None), unless the experiment's `variables:` gives them a start value as above. Every message is saved with its arrival time
in `streams/bci.messages.csv`; with `send_markers_to`, EDGE sends every marker back as JSON so the
other program knows when each stimulus appeared.

Any expression can also read the **latest sample of any device**: `$devices.eeg.Cz`,
`$devices.eye.x`, `$devices.eeg.age` (seconds since that sample), e.g. a rule
`when: "$devices.physio.eda > 5"`.

### Plug and play

Plug a device in while the builder is open and EDGE notices it within a few seconds, says what it
probably is, and offers to add it to the open experiment, already set up:

> **Cedrus RB-840 response pad connected** · probably · COM3 · USB 0403:6001
> As: response box on COM3 · ☑ Also add a “Button box” item to the screen “trial”
> **[Add to this experiment]** [Add as…] [Identify] [Not now]

**Add** creates the device with the right options (port, protocol, baud rate, the buttons named
`b1` … `b8`, the LSL stream's name, the eye tracker's address) and, where it makes sense, the matching
item on the screen where the participant answers: a Button box item wired to the new box, a Voice
recording item for a new microphone, a Gamepad item for a gamepad. A second monitor becomes the
participant's monitor. It is one step: Undo takes all of it back. When a device could be several
things (an Arduino, a plain USB-serial adapter), the notice asks what it is and lists the likely
choices ("Add as trigger output", "Add as button box …").

* **Devices tab**: every device of the experiment shows *Connected* or *Not connected* (matched by its
  port, the LSL stream's name or type, the eye tracker, the microphone's name). A device plugged into
  another USB socket often gets another port name (COM3 becomes COM5): the card says *On COM5 now* and
  a notice offers **Use COM5**.
* **Find connected devices** lists everything connected now, each with what it is and Add / Add as….
* **Unplugging** a device the experiment uses shows a warning straight away ("Cedrus RB-840 response pad
  was unplugged. The experiment uses it as “buttons”."). During a session, the Run page and the
  experimenter window show it too ("“buttons” is unplugged … until then its responses or triggers are
  lost"); the session keeps running, and a response box on a serial port reconnects by itself when it is plugged back in.
* **Preferences → Devices → Add recognised devices automatically** (off by default) adds a recognised
  device without asking (with an Undo); devices that need a choice still ask.
* **Command line**: `edge scan` lists what is connected with its identification and the device entry to
  paste into the experiment; `edge scan --watch` keeps going and prints a line for each device plugged
  in or out (`--json` for one JSON event per line). The assistant's `scan_hardware` tool returns the
  same identifications and the suggested additions.

**What is recognised** (the list is in `edge/hardware_db.py`):

| Looked for | How | Recognised as |
|---|---|---|
| USB / serial ports | the operating system's list (pyserial) | Cedrus RB-x40, Lumina, StimTracker, c-pod (by the name the device reports: *probably*); Brain Products TriggerBox, Black Box ToolKit, Current Designs fORP, MindWare, a g.tec Unicorn on Bluetooth (by name); Arduino (USB vendor 2341, 2A03), Teensy (16C0:0483), Raspberry Pi Pico (2E8A), Adafruit (239A), adapters with an FTDI (0403), CH340 (1A86), Prolific (067B) or Silicon Labs (10C4) chip: EDGE asks what is behind them |
| LSL streams | listening for their announcements (pylsl) | BioSemi, Brain Products (BrainAmp, LiveAmp, actiCHamp), g.tec (Unicorn, g.USBamp, g.Nautilus), OpenBCI, Muse, Tobii, Gazepoint, Pupil Labs; any EEG, gaze or marker stream by its type; channel names, units and rate come from the stream |
| Eye trackers | Tobii Pro SDK (tobii_research: model and serial number); Gazepoint Control on this computer (127.0.0.1:4242), asked for its product and serial number over the Open Gaze API (`GP3`, `GP3HD`; a port that is open but doesn't answer stays "probably") | `tobii` with its address, `gazepoint` |
| Gamepads and joysticks | pyglet | a Gamepad item |
| Microphones | sounddevice | a Voice recording item, or a voice key |
| Monitors | pyglet | a second monitor: the participant's monitor setting |
| LabJack U3 / U6 | USB vendor 0CD5 (Linux) or LabJackPython | `labjack` |
| Parallel ports | `/dev/parport*` (Linux), the inpout driver (Windows) | `parallel_port` or `parallel_inputs` |

"Probably" means only the device's name matched (many lab boxes use the same USB chip). Every backend
is optional: without pylsl, sounddevice or the Tobii SDK, that kind of device simply isn't looked for.
`pip install edge-experiments[serial]`, `[lsl]`, `[audio]`, `[tobii]` and `[labjack]` add them (gamepads and monitors need `[display]`).

**Your lab's devices**: put your own entries in `hardware.yaml` in EDGE's settings folder
(`~/.config/edge` on Linux, `~/Library/Application Support/EDGE` on macOS, `%APPDATA%\EDGE` on Windows).
They are checked before the built-in list, and the file is re-read when it changes:

```yaml
- id: lab3_box
  name: Lab 3 button box
  kind: serial                       # serial, lsl, gamepad, audio, monitor, tobii, gazepoint, labjack, parallel
  match: {vid: "2341", pid: "8036"}  # also: serial_number, text (description / manufacturer), lsl_name, lsl_type
  certainty: sure
  offers:
    - label: Button box
      device: {type: serial_inputs, id: buttons,
               options: {port: "{port}", protocol: byte, inputs: {1: left, 2: right}}}
      item: {type: device_response, label: Button box, props: {inputs: [left, right]}}
    - label: Trigger output
      device: {type: ttl_serial, id: triggers, options: {port: "{port}"}}
```

`{port}`, `{serial_number}`, `{name}` and named groups of a `text` or `lsl_name` pattern are filled in.
To find your device's identifiers, run `edge scan` with it plugged in (`vid`, `pid`, `serial number`,
`description`).

**Safety and privacy**: detection is passive. Serial ports are only listed, never opened: EDGE does not
send anything to a device it hasn't been told to use. The one exception is the **Identify** button on a
device recognised as Cedrus, which you click yourself: it asks the box for its name and model with
Cedrus's read-only XID query commands (`_c1`, `_d1`, `_d2`, `_d3`). LSL streams are found the way
LabRecorder finds them; Gazepoint is looked for on this computer only; nothing else on the network is
scanned. The builder looks every 2 seconds while its page is open and stops a minute after the page is
closed. Nothing is sent anywhere.

*Testing aid*: with the environment variable `EDGE_FAKE_HARDWARE=hw.json` the real detection is
replaced by the items listed in that file (a JSON list such as
`[{"kind": "serial", "port": "COM3", "vid": "0403", "pid": "6001", "serial_number": "FT1", "description": "RB-840"}]`),
re-read every poll, so editing the file "plugs" and "unplugs" devices. The tests and the browser checks
use it.

### Testing devices and timing

* **Test this device** in the device panel (or `edge test-device study.yaml [id]`): connects with a
  time limit and shows whether it's connected (and why not; a wrong serial port lists the existing
  ones), samples per second against the nominal rate, the first values, the button presses during
  the test, and a test marker (code 1, `edge_test`); when the device records a trigger channel, whether
  the marker came back and after how many ms. **simulated** runs the same test with its simulator.
* `edge timing-test` creates a timing experiment: a white patch flashes in the top-left corner and a
  short tone plays, each with a marker. Tape a light sensor over the corner and put a microphone at
  the speaker (inputs named `light` and `sound` on a response box, LabJack or voice key). The
  session report gives the **display latency**, the **audio latency** and the **trigger alignment**.

### Signal quality and impedance

Every device with a regularly sampled stream keeps its last 5 seconds, and `Device.quality()` computes from them
(see `edge/quality.py`): per EEG channel the RMS (µV), 50/60 Hz line noise, flat, saturated / railing, and the
impedance when the driver's `impedance()` returns it ({channel: kΩ}); for eye trackers the valid samples per eye,
pupil validity and tracking losses. The live monitor sends it every 2 s (`quality` events), the Run page shows a
green / amber / red channel grid, and `edge test-device` prints a summary line per stream. Impedance comes from:
`sim_eeg` (simulated), `gtec` with `mode: gds` and `impedance_at_start: true` (pygds `GetImpedance`, before
recording; also in Test this device), and `lsl_inlet` when an LSL stream of type `Impedance` is found on the same
computer (option `impedance_stream: auto`, or the stream's name; off by default). Otherwise the display says "not available from this device".
Channels in other units inside an EEG stream (accelerometer g, gyroscope °/s, battery %, counters) are not graded; the Unicorn's battery level is shown with its EEG (`battery_pct`), and a lost connection turns the stream red (`connection lost`).
Thresholds can be changed per device with the option `quality: {noisy_warn_uv: 80, line_bad_uv: 20, …}` (names in
`edge.quality.THRESHOLDS`). A driver can override `impedance()` / `impedance_note()`, or `quality()` itself.

### Simulators — `sim_eyetracker`, `sim_eeg`, `sim_physio`, `mouse_gaze`, `ttl_loopback`, `sim_inputs`, `sim_camera`
Each simulator runs on its own clock with configurable offset, drift (ppm) and transport jitter,
so dry runs exercise the full sync pipeline. `sim_eeg` can have bad channels on purpose
to show the signal-quality display: `faults: {C4: line_noise, P4: flat, Oz: noisy}` (clean by default). `mouse_gaze` lets you build gaze-contingent tasks at
your desk. `--dry-run` swaps every hardware driver for its simulator automatically.

## Writing a driver

```python
from edge.devices import Device, register

@register
class AcmeAmp(Device):
    type_name = "acme_amp"
    description = "Acme amplifier over TCP"
    capabilities = {"stream", "markers"}
    options_schema = {"host": {"type": "str", "default": "127.0.0.1"}}
    requires = ["acme_sdk"]                 # shown by `edge devices` if missing

    def connect(self):
        self.amp = acme_sdk.connect(self.options["host"])
        self.add_stream("eeg", channels=self.amp.channel_names, srate=1000, kind="EEG")

    def start(self):
        self.amp.start()
        self.spawn(self._read)              # background thread; exceptions are captured

    def _read(self):
        while not self.should_stop:
            for t_device, values in self.amp.read():
                self.emit("eeg", t_device, values)   # alignment is automatic

    def send_marker(self, marker):
        self.amp.annotate(marker.label)
```

Publish it from your own package via the `edge.devices` entry point and it appears in
`edge devices`, the builder and the validator.
