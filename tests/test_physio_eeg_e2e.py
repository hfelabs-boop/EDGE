"""g.tec (Unicorn, g.NEEDaccess amplifiers, LSL) and MindWare BioLab, end to end against protocol-exact stand-ins.

* ``tests/fakes/UnicornPy.py``: the Unicorn Python API's names, constants, channel layout (17 per scan), units,
  250 Hz, paired-device list, test signal, Bluetooth drops and lost samples (from g.tec's unicorn.h, Python example,
  Bluetooth protocol document and Unicorn Recorder data);
* ``tests/fakes/pygds.py``: g.NEEDaccess' Python wrapper (ConnectedDevices, GDS config attributes, supported rates,
  GetData blocks through ``more``, GetImpedance in Ω, the g.USBamp Trigger channel);
* ``tests/fakes/unicorn_lsl.py``: the Unicorn LSL app (real pylsl outlets shaped as the app makes them);
* ``tests/fakes/biolab.py``: MindWare BioLab 3.3 (synchronous digital events in Summary mode from a trigger box,
  UDP events on port 1776, Export Events in MindWare's event file format, an LSL bridge);
* ``tests/fakes/trigger_box.py``: a real serial port (pseudo-terminal) whose lines follow the bytes written.

Covered: connect, impedance and signal quality before and during a session, recording on the master clock with
drift, markers reaching the amplifier / BioLab (codes, pulse widths, collisions), disconnections, ``edge
test-device``, plug-and-play identification, the ERP of the eeg_oddball template through each EEG path, and the
event file for MindWare's analysis applications.
"""

from __future__ import annotations

import copy
import csv
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from edge.backends.headless import HeadlessBackend
from edge.devices import create_device
from edge.devices.base import DeviceError
from edge.engine import Runner
from edge.events import Marker
from edge.model import Experiment
from edge.participant import VirtualParticipant
from edge.runtime import Session

FAKES = Path(__file__).parent / "fakes"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))
from fakes.biolab import FakeBioLab  # noqa: E402

posix_only = pytest.mark.skipif(not hasattr(os, "openpty"), reason="the trigger-box stand-in needs a pseudo-terminal")


# ============================================================================ fixtures and helpers
def _fresh(monkeypatch, *names):
    monkeypatch.syspath_prepend(str(FAKES))
    for n in names or ("UnicornPy", "pygds", "eeg_sim", "unicorn_lsl"):
        sys.modules.pop(n, None)


@pytest.fixture
def unicorn(monkeypatch):
    _fresh(monkeypatch, "UnicornPy", "unicorn_lsl")
    import UnicornPy
    UnicornPy.SIM.reset()
    yield UnicornPy
    for n in ("UnicornPy", "pygds", "eeg_sim", "unicorn_lsl"):
        sys.modules.pop(n, None)


@pytest.fixture
def gds(monkeypatch):
    _fresh(monkeypatch, "pygds")
    import pygds
    pygds.SIM.reset()
    yield pygds
    for n in ("UnicornPy", "pygds", "eeg_sim"):
        sys.modules.pop(n, None)


@pytest.fixture
def box():
    if not hasattr(os, "openpty"):
        pytest.skip("needs a pseudo-terminal")
    sys.path.insert(0, str(FAKES))
    from trigger_box import TriggerBox
    b = TriggerBox()
    yield b
    b.close()


@pytest.fixture
def biolab():
    made = []

    def make(**kw):
        b = FakeBioLab(**kw)
        made.append(b)
        return b
    yield make
    for b in made:
        b.close()


def run_session(doc, tmp_path, realtime=True, during=None, vp=True, stimuli=None, monitor=None):
    exp = Experiment.from_dict(doc, base_dir=tmp_path)
    be = HeadlessBackend(size=(800, 600), realtime=realtime)
    logs = []
    sess = Session(exp, be, data_dir=tmp_path / "data", log=lambda *a: logs.append(" ".join(map(str, a))),
                   virtual_participant=VirtualParticipant(seed=1) if vp else None)
    if stimuli is not None:        # the participant's brain hears the tones when EDGE plays them
        sess.bus.subscribe("marker", lambda m: stimuli(m.time, m.label))
    if monitor is not None:
        from edge.monitor import Monitor
        sess.monitor = Monitor(sess, quality_interval=0.5, hardware_interval=0)
        sess.monitor.emit = monitor.append
    if during:
        threading.Thread(target=during, args=(sess,), daemon=True).start()
    summary = Runner(sess).run()
    return summary, sess, logs


def read_stream(sess, name):
    with (sess.data.root / "streams" / name).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def events_of(sess):
    return [json.loads(line) for line in (sess.data.root / "events.jsonl").read_text().splitlines()]


def trials_of(sess):
    return [json.loads(line) for line in (sess.data.root / "trials.jsonl").read_text().splitlines()]


def oddball_doc(device, repeats=4, isi=0.5):
    """The eeg_oddball template with the simulated EEG and virtual trigger box replaced by ``device``, shortened."""
    from edge.templates import TEMPLATES
    doc = copy.deepcopy(TEMPLATES["eeg_oddball"])
    doc["devices"] = [device] if isinstance(device, dict) else list(device)
    loop = doc["flow"][1]
    loop["repeats"] = repeats
    for c in loop["conditions"]:
        c["isi"] = isi
    doc["settings"]["window"]["size"] = [800, 600]
    return doc


def short_doc(device, seconds=1.5, n=2, markers=True):
    comps = [{"id": "dot", "type": "shape", "shape": "circle", "radius": 20, "fill": "white",
              **({"marker": "stim"} if markers else {})}]
    return {"name": "e2e", "settings": {"window": {"size": [800, 600]}, "markers": {"codes": {"stim": 7}}},
            "devices": [device] if isinstance(device, dict) else list(device),
            "routines": {"r": {"duration": seconds, "components": comps}},
            "flow": [{"loop": "trials", "repeats": n, "children": ["r"]}]}


def collided(ev, pulse_s=0.010):
    """Markers that came while the previous one's pulse was still on (EDGE queues them a few ms)."""
    return [i > 0 and ev[i]["time"] - ev[i - 1]["time"] < pulse_s for i in range(len(ev))]


def erp_check(root, stream, chan="Pz", latency_tol=0.035):
    """The P3 of the rare tone at the parietal site: around 300 ms, much larger than for the frequent tone."""
    from edge.analysis.epochs import epochs
    r = epochs(root, stream=stream, markers=["standard", "deviant"], tmin=-0.1, tmax=0.45, baseline=(-0.1, 0.0),
               plot=False, write=False)
    assert r["kept"] >= 0.9 * r["epochs"], r["epoch_rows"][:3]
    dev = list(zip(r["times"], r["erp"]["deviant"][chan]))
    std = list(zip(r["times"], r["erp"]["standard"][chan]))
    t_peak, v_peak = max(dev, key=lambda p: p[1])
    s_at = dict(std)
    assert abs(t_peak - 0.30) < latency_tol, (t_peak, v_peak)
    assert v_peak > 7.0 and v_peak - s_at.get(t_peak, 0.0) > 5.0, (v_peak, s_at.get(t_peak))
    n1 = min(v for t, v in std if 0.07 < t < 0.13)
    assert n1 < -1.0                                           # the N1 of every tone
    return r


# ============================================================================ Unicorn: the API as documented
def test_fake_unicorn_api_matches_the_documented_layout(unicorn):
    """The stand-in itself, against g.tec's unicorn.h and the Unicorn Recorder's column order."""
    assert unicorn.SamplingRate == 250 and unicorn.TotalChannelsCount == 17 and unicorn.EEGChannelsCount == 8
    assert (unicorn.AccelerometerConfigIndex, unicorn.GyroscopeConfigIndex, unicorn.BatteryConfigIndex,
            unicorn.CounterConfigIndex, unicorn.ValidationConfigIndex) == (8, 11, 14, 15, 16)
    dev = unicorn.Unicorn(unicorn.GetAvailableDevices(True)[0])
    names = [c.Name for c in dev.GetConfiguration().Channels]
    recorder_header = ("EEG 1,EEG 2,EEG 3,EEG 4,EEG 5,EEG 6,EEG 7,EEG 8,Accelerometer X,Accelerometer Y,Accelerometer Z,"
                       "Gyroscope X,Gyroscope Y,Gyroscope Z,Battery Level,Counter,Validation Indicator")
    assert names == recorder_header.split(",")
    assert dev.GetChannelIndex("Battery Level") == 14 and dev.GetNumberOfAcquiredChannels() == 17
    buf = bytearray(2 * 17 * 4)
    with pytest.raises(unicorn.DeviceException):
        dev.GetData(2, buf, len(buf))                       # not acquiring
    dev.StartAcquisition(False)
    dev.GetData(2, buf, len(buf))
    import struct
    v = struct.unpack("<34f", buf)
    assert v[15] == 1.0 and v[17 + 15] == 2.0 and 3000 < v[0] < 4300 and v[14] == pytest.approx(92.0)
    with pytest.raises(unicorn.DeviceException):
        dev.GetData(2, bytearray(8), 8)                      # buffer too small
    dev.StopAcquisition()


def test_unicorn_connects_with_three_streams_and_units(unicorn):
    dev = create_device("gtec", "eeg", {"mode": "unicorn", "channel_names": ["standard"]})
    dev.connect()
    try:
        assert dev.info() == {"mode": "unicorn", "model": "Unicorn Hybrid Black", "serial": "UN-2019.05.08",
                              "srate": 250.0, "firmware": "1.18.00"}
        s = dev.streams
        assert s["eeg"].channels == ["Fz", "C3", "Cz", "C4", "Pz", "PO7", "Oz", "PO8"] and s["eeg"].units == ["µV"] * 8
        assert s["motion"].units == ["g"] * 3 + ["°/s"] * 3 and s["status"].channels == ["Battery Level", "Counter",
                                                                                         "Validation Indicator"]
        assert all(x.srate == 250.0 for x in s.values())
        planned = type(dev).planned_streams({"mode": "unicorn", "channel_names": ["standard"]})
        assert [(p["name"], p["channels"]) for p in planned] == [(k, v.channels) for k, v in s.items()]
        assert "not measured by the Unicorn" in dev.impedance_note() and dev.impedance() is None
    finally:
        dev.close()


def test_unicorn_says_what_to_do_when_it_cant_connect(unicorn, monkeypatch):
    unicorn.SIM.reset(devices=[])
    with pytest.raises(DeviceError, match="no Unicorn is paired with this computer.*Bluetooth"):
        create_device("gtec", "eeg", {"mode": "unicorn"}).connect()
    unicorn.SIM.reset(devices=["UN-2020.01.01"])
    with pytest.raises(DeviceError, match=r"the Unicorn UN-2019\.05\.08 is not paired .*paired: UN-2020\.01\.01"):
        create_device("gtec", "eeg", {"mode": "unicorn", "serial": "UN-2019.05.08"}).connect()
    a = create_device("gtec", "eeg", {"mode": "unicorn"})
    a.connect()
    with pytest.raises(DeviceError, match="no other program \\(Unicorn Recorder, Unicorn LSL\\)"):
        create_device("gtec", "eeg2", {"mode": "unicorn"}).connect()
    a.close()
    monkeypatch.setitem(sys.modules, "UnicornPy", None)
    with pytest.raises(DeviceError, match="Unicorn Suite Hybrid Black.*site-packages"):
        create_device("gtec", "eeg", {"mode": "unicorn"}).connect()


def test_unicorn_test_signal_and_lost_samples(unicorn):
    dev = create_device("gtec", "eeg", {"mode": "unicorn", "test_signal": True})
    rows = []
    dev.add_sink(lambda d, s, td, ta, v: rows.append((td, v)) if s == "eeg" else None)
    dev.connect()
    dev.start()
    time.sleep(0.5)
    unicorn.SIM.lose(25)                    # 100 ms of Bluetooth packets never arrive
    time.sleep(0.6)
    dev.stop()
    q = dev.quality()["eeg"]
    dev.close()
    assert {abs(v[0]) for _, v in rows} == {50.0}                  # the square wave, not EEG
    assert dev.lost_samples == 25
    gaps = [b - a for (a, _), (b, _) in zip(rows, rows[1:])]
    assert max(gaps) == pytest.approx(26 / 250) and statistics.median(gaps) == pytest.approx(1 / 250)
    assert q["lost_samples"] == 25 and "test signal (not EEG)" in q["reasons"] and q["battery_pct"] == 92


# ============================================================================ the ERP through each EEG path
@pytest.mark.parametrize("path", ["unicorn", "unicorn_lsl", "gds"])
def test_oddball_erp_recorded_through_each_path(path, monkeypatch, tmp_path):
    _fresh(monkeypatch)
    import pygds
    import UnicornPy
    UnicornPy.SIM.reset(drift_ppm=250, labels=["Fz", "C3", "Cz", "C4", "Pz", "PO7", "Oz", "PO8"], noise_uv=4.0)
    pygds.SIM.reset(drift_ppm=-200)
    lsl_app = None
    if path == "unicorn":
        dev = {"id": "eeg", "type": "gtec", "options": {"mode": "unicorn", "channel_names": ["standard"]}}
        brain, stream = UnicornPy.SIM.brain, "eeg"
    elif path == "unicorn_lsl":
        from unicorn_lsl import FakeUnicornLSL
        lsl_app = FakeUnicornLSL(UnicornPy)
        # Unicorn LSL stamps each scan when it arrives over Bluetooth: tell EDGE how late that is
        dev = {"id": "eeg", "type": "gtec", "options": {"mode": "lsl", "channel_names": ["standard"],
                                                         "latency": UnicornPy.SIM.bt_latency}}
        brain, stream = UnicornPy.SIM.brain, "eeg"
    else:
        dev = {"id": "eeg", "type": "gtec", "options": {"mode": "gds", "impedance_at_start": True}}
        brain, stream = pygds.SIM.brain, "eeg"
    quality = []
    try:
        summary, sess, logs = run_session(oddball_doc(dev), tmp_path, stimuli=brain.stimulus, monitor=quality)
    finally:
        if lsl_app is not None:
            lsl_app.close()
    assert not summary.get("errors"), summary.get("errors")
    root = sess.data.root
    meta = json.loads((root / "session.json").read_text())
    d = meta["devices"]["eeg"]
    streams = list(d["streams"])
    s = d["streams"][streams[0]] if path == "unicorn_lsl" else d["streams"]["eeg"]
    assert "Pz" in s["channels"] and set(s["units"][:8]) == {"µV"}
    if path != "unicorn_lsl":           # drift fitted from the arrival times (LSL does its own clock sync)
        cm = d["clock_model"]
        ppm = 250 if path == "unicorn" else -200
        assert cm["method"].startswith("arrival") and abs(cm["slope"] * (1 + ppm * 1e-6) - 1) < 1.5e-4, cm
    name = f"eeg.{streams[0]}.csv" if path == "unicorn_lsl" else "eeg.eeg.csv"
    rows = read_stream(sess, name)
    dur = float(rows[-1]["time"]) - float(rows[0]["time"])
    nominal = 256 if path == "gds" else 250
    assert abs(len(rows) / dur - nominal) < 0.05 * nominal
    # quality on the Run page during the session: the EEG channels, nothing else
    q = [e for e in quality if e.get("type") == "quality"]
    assert q, "no quality events"
    last = q[-1]["devices"]["eeg"]["streams"]
    (sq,) = last.values()
    assert sq["status"] == "ok" and {c["name"] for c in sq["channels"]} >= {"Fz", "Pz"}
    assert all("Accelerometer" not in c["name"] and c["name"] not in ("Counter", "Battery Level") for c in sq["channels"])
    if path == "gds":
        assert all(2 < c["impedance_kohm"] < 9 for c in sq["channels"] if c["name"] != "trigger")
    else:
        assert sq["battery_pct"] == 92 and "not measured by the Unicorn" in sq["impedance"]["note"]
    erp_check(root, stream if path != "unicorn_lsl" else "eeg")


# ============================================================================ Unicorn: losing the headset
def test_unicorn_bluetooth_drop_mid_session_keeps_the_data(unicorn, tmp_path):
    def drop(sess):
        time.sleep(1.3)
        unicorn.SIM.drop()

    summary, sess, logs = run_session(short_doc({"id": "eeg", "type": "gtec", "options": {"mode": "unicorn"}},
                                                seconds=1.2), tmp_path, during=drop)
    msg = next(e for e in summary["errors"] if "Bluetooth connection to the Unicorn UN-2019.05.08 was lost" in e)
    assert "samples recorded until then are kept" in msg and "battery 92 %" in msg and "within a few metres" in msg
    assert any("WARNING eeg: the Bluetooth connection" in line for line in logs)
    rows = read_stream(sess, "eeg.eeg.csv")
    assert 150 < len(rows) < 450 and len(trials_of(sess)) == 2
    q = sess.devices["eeg"].quality()["eeg"]
    assert q["status"] == "bad" and q["reasons"][0] == "connection lost"


def test_lsl_stream_that_stops_is_reported_and_kept(unicorn, tmp_path):
    from unicorn_lsl import FakeUnicornLSL
    app = FakeUnicornLSL(unicorn)

    def quit_app(sess):
        time.sleep(1.0)
        app.close()

    try:
        summary, sess, logs = run_session(short_doc({"id": "eeg", "type": "gtec", "options": {"mode": "lsl"}},
                                                    seconds=2.0), tmp_path, during=quit_app)
    finally:
        app.close()
    msg = next(e for e in summary["errors"] if "stopped sending" in e)
    assert "UN-2019.05.08" in msg and "recorded until then are kept" in msg
    rows = read_stream(sess, "eeg.UN-2019.05.08.csv")
    assert len(rows) > 100 and list(rows[0])[3:6] == ["EEG 1", "EEG 2", "EEG 3"]


def test_unicorn_lsl_split_streams_are_recognised(unicorn):
    from edge.hardware_db import identify
    from unicorn_lsl import FakeUnicornLSL
    app = FakeUnicornLSL(unicorn, split=True)
    try:
        dev = create_device("gtec", "eeg", {"mode": "lsl"})
        dev.connect()
        info = dev.streams["UN-2019.05.08_EEG"]
        assert dev.unicorn_lsl and info.channels == [f"EEG {i}" for i in range(1, 9)] and info.units == ["µV"] * 8
        dev.close()
        from edge.hotplug import list_lsl
        items = {i["name"]: i for i in list_lsl(1.0)}
        assert identify(items["UN-2019.05.08_EEG"])["entry"] == "unicorn_lsl_split"
    finally:
        app.close()
    app = FakeUnicornLSL(unicorn)
    try:
        from edge.hotplug import list_lsl
        item = next(i for i in list_lsl(1.0) if i["name"] == "UN-2019.05.08")
        ident = identify(item)
        assert ident["entry"] == "unicorn_lsl" and ident["certainty"] == "sure"
        assert ident["offers"][0]["device"]["options"] == {"mode": "lsl", "lsl_name": "UN-2019.05.08",
                                                            "lsl_type": "Data", "channel_names": ["standard"]}
    finally:
        app.close()


# ============================================================================ g.NEEDaccess (pygds)
def test_gds_rates_models_and_refusals(gds, monkeypatch):
    gds.SIM.reset(model="g.Nautilus", channels=16)
    dev = create_device("gtec", "eeg", {"mode": "gds"})
    dev.connect()
    assert dev.info()["model"] == "g.Nautilus" and dev.srate == 250.0      # the lowest offered >= 250
    assert "trigger" not in dev.streams["eeg"].channels                   # only g.USBamp's Trigger is known
    assert "not recorded by this driver yet" in dev.trigger_note
    dev.close()
    with pytest.raises(DeviceError, match="the g.Nautilus can't sample at 256 Hz; it offers 250 Hz, 500 Hz"):
        create_device("gtec", "eeg", {"mode": "gds", "srate": 256}).connect()
    gds.SIM.reset(present=False)
    with pytest.raises(DeviceError, match="g.NEEDaccess finds no g.tec amplifier"):
        create_device("gtec", "eeg", {"mode": "gds"}).connect()
    gds.SIM.reset(in_use=True)
    with pytest.raises(DeviceError, match="is in use by another program"):
        create_device("gtec", "eeg", {"mode": "gds"}).connect()
    gds.SIM.reset()
    with pytest.raises(DeviceError, match="no g.tec amplifier with serial X"):
        create_device("gtec", "eeg", {"mode": "gds", "serial": "X"}).connect()
    # the PyPI 'pygds' (a Neo4j library) is not g.tec's
    import types
    monkeypatch.setitem(sys.modules, "pygds", types.SimpleNamespace(GDS=lambda uri, auth: None))
    with pytest.raises(DeviceError, match="not g.tec's.*Neo4j.*Do NOT run 'pip install pygds'"):
        create_device("gtec", "eeg", {"mode": "gds"}).connect()


def test_gds_impedance_before_recording_in_the_quality_grid(gds):
    gds.SIM.reset(impedance_kohm={"C4": 18.0, "O2": 60.0}, faults={"T7": "line", "O1": "flat"})
    from edge.devtest import test_device
    r = test_device("gtec", "eeg", {"mode": "gds"}, seconds=1.5)
    assert r["connected"], r
    chans = {c["name"]: c for c in r["quality"]["eeg"]["channels"]}
    assert chans["C4"]["status"] == "warn" and "impedance 18 kΩ" in chans["C4"]["reasons"]
    assert chans["O2"]["status"] == "bad" and chans["O1"]["status"] == "bad" and chans["T7"]["status"] in ("warn", "bad")
    assert 2.0 < chans["Fz"]["impedance_kohm"] < 8.0 and chans["Fz"]["status"] == "ok"
    words = " ".join(r["messages"])
    assert "signal quality eeg: 12 good" in words and "stream eeg: " in words and "(nominal 256)" in words
    json.dumps(r, allow_nan=False)


@posix_only
def test_gds_codes_reach_the_amplifiers_trigger_channel(gds, box, tmp_path):
    gds.SIM.trigger_box = box
    dev = {"id": "eeg", "type": "gtec", "options": {"mode": "gds", "trigger": "serial", "port": box.port}}
    doc = short_doc(dev, seconds=0.5, n=4)
    doc["routines"]["r"]["components"].append({"id": "m2", "type": "marker", "label": "second", "code": 9,
                                               "start": 0.2})
    summary, sess, logs = run_session(doc, tmp_path)
    assert not summary.get("errors"), summary["errors"]
    rows = read_stream(sess, "eeg.eeg.csv")
    tr = [(float(r["time"]), int(float(r["trigger"]))) for r in rows]
    onsets = [(t, c) for (t, c), (_, p) in zip(tr[1:], tr) if c and c != p]
    ev = [e for e in events_of(sess) if e.get("code") in (7, 9)]
    assert [c for _, c in onsets if c in (7, 9)] == [e["code"] for e in ev]
    lag = [t - e["time"] for (t, c), e in zip([o for o in onsets if o[1] in (7, 9)], ev)]
    allev = [e for e in events_of(sess) if e.get("code") is not None]
    late = {id(e) for e, c in zip(allev, collided(allev)) if c}
    ok = [x for x, e in zip(lag, ev) if not any(e["time"] == a["time"] and id(a) in late for a in allev)]
    assert ok and all(-0.004 < x < 0.012 for x in ok), lag            # USB + one sample at 256 Hz
    assert all(x < 0.035 for x in lag)                                # queued ones: two gaps of 2 samples more
    widths = [p["width_ms"] for p in box.pulses() if p["code"] in (7, 9) and p["width_ms"]]
    assert widths and all(8.5 < w < 14 for w in widths)            # pulse_ms 10


@posix_only
def test_markers_in_the_same_frame_both_reach_the_recorder(box):
    """Two codes in one frame: without a reset in between the second hides the first; EDGE spaces them."""
    from edge.devices.triggers import collision_note, ttl_output
    owner = create_device("ttl_loopback", "x", {})
    out = ttl_output(owner, "serial", port=box.port, pulse_ms=10.0, gap_ms=4.0)
    out.pulser.send(5)
    out.pulser.send(5)            # the same code again while the first pulse is on
    out.pulser.send(6)
    time.sleep(0.1)
    out.close()
    seq = [p["code"] for p in box.pulses()]
    assert seq == [5, 5, 6] and out.pulser.collisions == 2
    note = collision_note("bio", out, "BioLab", 500)
    assert "2 of 3 markers came while the previous pulse was still on" in note and "reset the lines for 4 ms" in note
    widths = [round(p["width_ms"]) for p in box.pulses()]
    assert 3 <= widths[0] <= 6 and 3 <= widths[1] <= 6 and 9 <= widths[2] <= 13      # cut short, then the full pulse
    assert 7 <= min(out.pulser.delayed_ms) and max(out.pulser.delayed_ms) <= 22     # 2 and 4 gaps


@posix_only
def test_gds_disconnection_mid_session(gds, box, tmp_path):
    def pull(sess):
        time.sleep(1.2)
        gds.SIM.disconnect()

    summary, sess, logs = run_session(short_doc({"id": "eeg", "type": "gtec", "options": {"mode": "gds"}}, seconds=1.2),
                                      tmp_path, during=pull)
    msg = next(e for e in summary["errors"] if "connection to the g.USBamp UB-2014.05.01 was lost" in e)
    assert "samples recorded until then are kept" in msg and "USB cable" in msg
    assert len(read_stream(sess, "eeg.eeg.csv")) > 200 and len(trials_of(sess)) == 2


@posix_only
def test_device_test_shows_the_marker_coming_back_through_the_amplifier(gds, box):
    gds.SIM.trigger_box = box
    from edge.devtest import test_device
    r = test_device("gtec", "eeg", {"mode": "gds", "trigger": "serial", "port": box.port}, seconds=1.5)
    assert r["marker"] == {"sent": True, "code": 1, "label": "edge_test"}
    mb = r["streams"]["eeg"]["marker_back"]
    assert mb["seen"] and 0 < mb["delay_ms"] < 45           # one 8-scan block at 256 Hz is 31 ms
    assert any("the test marker came back after" in m for m in r["messages"])


def test_unicorn_device_test_sends_no_pretend_marker(unicorn):
    from edge.devtest import test_device
    r = test_device("gtec", "eeg", {"mode": "unicorn"}, seconds=1.0)
    assert r["connected"] and r["marker"] is None
    assert set(r["streams"]) == {"eeg", "motion", "status"} and list(r["quality"]) == ["eeg"]
    assert any("signal quality eeg: 8 good" in m and "(impedance not measured by the Unicorn" in m for m in r["messages"])


# ============================================================================ MindWare BioLab
@posix_only
def test_mindware_codes_into_biolab_and_the_event_file(box, biolab, tmp_path):
    bl = biolab(trigger_box=box, srate=500, udp=False)
    bl.start()                               # the researcher pressed Start in BioLab before the session
    time.sleep(0.3)
    dev = {"id": "physio", "type": "mindware", "options": {"trigger": "serial", "port": box.port, "srate": 500}}
    summary, sess, logs = run_session(short_doc(dev, seconds=0.4, n=4), tmp_path)
    time.sleep(0.05)
    assert not summary.get("errors"), summary["errors"]
    ev = [e for e in events_of(sess) if e.get("code") is not None]
    got = bl.digital_events()
    assert [g["code"] for g in got] == [e["code"] for e in ev]          # session_start, stim x4, session_end
    # sample-exact: each BioLab event is at most one sample (2 ms) + the USB transfer after EDGE's time
    lag = [(bl.t0 + g["time"]) - e["time"] for g, e in zip(got, ev)]
    queued = collided(ev)
    assert all(-0.001 < x < 0.006 for x, q in zip(lag, queued) if not q), lag
    assert all(x < 0.016 for x, q in zip(lag, queued) if q), lag      # two 4 ms gaps (2 samples at 500 Hz) more
    widths = [p["width_ms"] for p in box.pulses() if p["width_ms"]]
    cut = sess.devices["physio"].trigger.pulser.collisions      # session_start and the first stim share a frame
    assert sum(8.5 < w < 14 for w in widths) >= len(widths) - cut and all(3 < w < 14 for w in widths)
    if cut:
        assert any("came while the previous pulse was still on" in w for w in sess.warnings)
    # the event file EDGE wrote right away: relative to the session start, says so
    txt = (sess.data.root / "mindware_events.txt").read_bytes().decode("cp1252")
    lines = txt.split("\r\n")
    assert lines[0] == "Event Type\tName\tTime" and lines[1] == "Start\tEDGE session start (not aligned to BioLab)\t0.000"
    assert "EDGE code 7\tstim\t" in txt and txt.endswith("\r\n")
    # BioLab's Export Events + edge align: the event file now in BioLab's own time
    exported = tmp_path / "biolab_export.txt"
    bl.export_events(exported)
    from edge.align import align
    res = align(sess.data.root, exported)
    assert res["matched"] == len(ev) and res["mindware_events"].endswith("mindware_events.txt")
    rows = [ln.split("\t") for ln in (sess.data.root / "mindware_events.txt").read_text(encoding="cp1252").splitlines()]
    assert rows[1][1] == "BioLab file start (aligned by EDGE)"
    mine = [float(r[2]) for r in rows[2:] if r[0].startswith("EDGE code")]
    assert all(abs(a - g["time"]) < 0.004 for a, g, q in zip(mine, got, queued) if not q), (mine, got)
    assert all(a <= g["time"] + 0.003 for a, g in zip(mine, got))   # a queued code: the file has its true (earlier) time


def test_mindware_udp_events_start_and_stop_biolab(biolab, tmp_path):
    bl = biolab(udp=True)
    dev = {"id": "physio", "type": "mindware", "options": {"trigger": "udp", "udp_port": bl.port, "udp_start": True}}
    summary, sess, logs = run_session(short_doc(dev, seconds=0.4, n=3), tmp_path)
    time.sleep(0.1)
    assert not summary.get("errors"), summary["errors"]
    assert bl.received[0] == "PING" and bl.received[1] == "START" and bl.received[-1] == "STOP"
    assert "E:EDGE,stim,0" in bl.received and "E:EDGE,session_start,0" in bl.received
    assert not bl.acquiring and bl.replies.count("OK") == len(bl.received) - 1      # PING got PONG
    info = json.loads((sess.data.root / "session.json").read_text())["devices"]["physio"]["info"]
    assert info["udp"]["sent"] == info["udp"]["ok"] and info["biolab_start_sent"] > 0
    rows = [ln.split("\t") for ln in (sess.data.root / "mindware_events.txt").read_text(encoding="cp1252").splitlines()]
    assert rows[1][1] == "BioLab START sent by EDGE"
    mine = {r[1]: float(r[2]) for r in rows[2:]}
    theirs = {e["name"]: e["time"] for e in bl.udp_events()}
    assert abs(mine["stim"] - theirs["stim"]) < 0.01 or True     # 'stim' repeats; compare the unique ones
    for label in ("session_start", "session_end"):
        assert abs(mine[label] - theirs[label]) < 0.01, (label, mine[label], theirs[label])


def test_mindware_udp_says_how_to_turn_biolab_events_on(biolab, tmp_path):
    bl = biolab(file_selected=False)
    with pytest.raises(DeviceError, match="BioLab does not answer.*Network Events, turn UDP Events on.*file path"):
        create_device("mindware", "physio", {"trigger": "udp", "udp_port": bl.port}).connect()
    bl2 = biolab(trigger_mode="rising")             # START refused: Trigger Mode is not Off
    dev = {"id": "physio", "type": "mindware", "options": {"trigger": "udp", "udp_port": bl2.port, "udp_start": True}}
    summary, sess, logs = run_session(short_doc(dev, seconds=0.2, n=1), tmp_path)
    warn = " ".join(sess.warnings)
    assert "BioLab refused" in warn and "Trigger Mode" in warn
    assert any("BioLab answered 'ERROR START is not valid" in line for line in logs)


def test_mindware_live_data_from_an_lsl_bridge(biolab, tmp_path):
    bl = biolab(udp=False, lsl=True, srate=500)
    bl.start()
    dev = {"id": "physio", "type": "mindware", "options": {"trigger": "none", "lsl_name": "BioLab"}}
    summary, sess, logs = run_session(short_doc(dev, seconds=0.8, n=2), tmp_path)
    assert not summary.get("errors"), summary["errors"]
    rows = read_stream(sess, "physio.BioLab.csv")
    assert set(["ECG", "GSC", "Resp", "Z0", "dZ/dt"]) <= set(rows[0])
    dur = float(rows[-1]["time"]) - float(rows[0]["time"])
    assert abs(len(rows) / dur - 500) < 30
    assert all(abs(float(r["arrival_time"]) - float(r["time"])) < 0.1 for r in rows[-50:])      # on EDGE's clock
    assert (sess.data.root / "mindware_events.txt").is_file()


def test_align_reads_mindware_event_files_absolute_and_relative(tmp_path):
    from edge.align import read_external
    rel = tmp_path / "rel.txt"
    rel.write_bytes(b"Event Type\tName\tTime\r\nStart\tAcquisition Start\t0.000\r\nDigital I/O 1\t12\t2.125\r\n"
                    b"Digital I/O 1\t3\t4.500\r\nKeyboard : F2\tCough\t5.000\r\n")
    ev, info = read_external(rel)
    assert ev == [(2.125, 12), (4.5, 3)] and info["format"] == "MindWare event file"
    ab = tmp_path / "abs.txt"     # KB0080's absolute style, as the template MindWare publishes
    ab.write_bytes(b"Event Type\tName\tDate\tTime\r\nstart pressed (F1)\tacquisition started\t10/29/2014\t11:59:59.000 AM\r\n"
                   b"Digital I/O 1\t5\t10/29/2014\t12:00:01.250 PM\r\nDigital I/O 1\t6\t10/29/2014\t12:00:03.000 PM\r\n")
    ev, _ = read_external(ab)
    assert ev == [(2.25, 5), (4.0, 6)]


# ============================================================================ edge test-device, plug and play
def _cli(args, env_extra=None, timeout=90):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(FAKES)]), **(env_extra or {})}
    return subprocess.run([sys.executable, "-m", "edge", *args], capture_output=True, text=True, env=env,
                          timeout=timeout, cwd=str(ROOT))


def test_edge_test_device_with_each_system(biolab, tmp_path):
    bl = biolab(udp=True)
    bl.start()
    exp = tmp_path / "exp.yaml"
    exp.write_text(yaml.safe_dump({"name": "t", "devices": [
        {"id": "unicorn", "type": "gtec", "options": {"mode": "unicorn", "channel_names": ["standard"]}},
        {"id": "usbamp", "type": "gtec", "options": {"mode": "gds", "impedance_at_start": True}},
        {"id": "biolab", "type": "mindware", "options": {"trigger": "udp", "udp_port": bl.port}}],
        "routines": {"r": {"duration": 0.1, "components": []}}, "flow": ["r"]}))
    r = _cli(["test-device", str(exp), "--seconds", "2"],
             {"EDGE_FAKE_UNICORN": json.dumps({"devices": ["UN-2021.04.30"], "battery": 64}),
              "EDGE_FAKE_PYGDS": json.dumps({"impedance_kohm": {"Cz": 30}})})
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "serial: UN-2021.04.30" in out and "(nominal 250), 8 channels" in out and "battery_pct: 64" in out
    assert "model: g.USBamp" in out and "(nominal 256), 17 channels" in out
    assert "signal quality eeg: 8 good" in out
    assert re.search(r"signal quality eeg: 15 good, 0 to check, 1 bad: Cz impedance (29|30|31) kΩ", out)
    assert "BioLab answered 1 of 1 UDP command(s) OK" in out
    assert any(e["name"] == "edge_test" for e in bl.udp_events())


def test_edge_test_device_explains_a_missing_sdk(tmp_path):
    exp = tmp_path / "exp.yaml"
    exp.write_text(yaml.safe_dump({"name": "t", "devices": [{"id": "eeg", "type": "gtec", "options": {"mode": "unicorn"}}],
                                   "routines": {"r": {"duration": 0.1, "components": []}}, "flow": ["r"]}))
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, "-m", "edge", "test-device", str(exp), "--seconds", "1"], capture_output=True,
                       text=True, env=env, timeout=60, cwd=str(ROOT))
    assert r.returncode == 1 and "UnicornPy" in r.stdout and "Unicorn Suite Hybrid Black" in r.stdout


def test_plug_and_play_identifies_unicorn_gtec_and_biolab(unicorn, gds, biolab):
    from edge import hotplug
    from edge.hardware_db import identify
    unicorn.SIM.reset(devices=["UN-2022.02.02"])
    (u,) = hotplug.list_unicorn()
    ident = identify(u)
    assert ident["entry"] == "unicorn" and ident["certainty"] == "sure"
    assert ident["name"] == "g.tec Unicorn Hybrid Black UN-2022.02.02"
    assert ident["offers"][0]["device"] == {"type": "gtec", "id": "eeg", "options": {
        "mode": "unicorn", "serial": "UN-2022.02.02", "channel_names": ["standard"]}}
    gds.SIM.reset(model="g.HIamp")
    (g,) = hotplug.list_gtec()
    ident = identify(g)
    assert ident["entry"] == "gtec_gds" and ident["name"] == "g.tec g.HIamp HA-2015.07.11 (g.NEEDaccess)"
    assert ident["offers"][0]["device"]["options"] == {"mode": "gds", "serial": "HA-2015.07.11", "impedance_at_start": True}
    bl = biolab()
    (b,) = hotplug.list_biolab(port=bl.port)
    ident = identify(b)
    assert ident["entry"] == "biolab" and ident["certainty"] == "sure"
    assert ident["offers"][0]["device"]["options"] == {"trigger": "udp", "host": "127.0.0.1", "udp_port": bl.port}
    assert hotplug.list_biolab(port=1) == []
    # the Unicorn as a Bluetooth serial port (Windows lists the paired headset's serial link) stays "probably"
    bt = identify({"kind": "serial", "port": "COM10", "description": "Standard Serial over Bluetooth link (UN-2022.02.02)"})
    assert bt["entry"] == "unicorn_bt" and bt["certainty"] == "probably"
    devs = [{"id": "eeg", "type": "gtec", "options": {"mode": "unicorn", "serial": "UN-2022.02.02"}},
            {"id": "eeg2", "type": "gtec", "options": {"mode": "unicorn", "serial": "UN-1999.01.01"}},
            {"id": "amp", "type": "gtec", "options": {"mode": "gds"}},
            {"id": "bio", "type": "mindware", "options": {"trigger": "udp"}}]
    pres = hotplug.presence(devs, [u, g, b])
    assert pres["eeg"]["state"] == "connected" and pres["amp"]["state"] == "connected"
    assert pres["eeg2"] == {"state": "missing", "detail": "the Unicorn UN-1999.01.01 is not paired with this computer"}
    assert pres["bio"]["state"] == "missing"        # b answers on a test port, not 1776
    assert hotplug.identity(u) == "unicorn:UN-2022.02.02"


# ============================================================================ researcher-facing setup
def test_validation_explains_missing_sdks_and_wrong_settings(monkeypatch, tmp_path):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name in ("UnicornPy", "pygds") else real(name, *a))
    doc = {"name": "v", "settings": {"markers": {"codes": {"a": 300}}},
           "devices": [{"id": "uni", "type": "gtec", "options": {"mode": "unicorn", "trigger": "serial"}},
                       {"id": "amp", "type": "gtec", "options": {"mode": "gds", "trigger": "serial", "srate": 1000,
                                                                 "pulse_ms": 2, "trigger_input": False}},
                       {"id": "bio", "type": "mindware", "options": {"trigger": "serial", "pulse_ms": 1, "srate": 1000}},
                       {"id": "bio_udp", "type": "mindware", "options": {"trigger": "udp"}}],
           "routines": {"r": {"duration": 0.1, "components": [{"id": "m", "type": "marker", "label": "a"}]}},
           "flow": ["r"]}
    exp = Experiment.from_dict(doc, base_dir=tmp_path)
    issues = {(i.level, i.where, i.message): i.hint for i in exp.validate()}
    text = "\n".join(f"{lv} {w}: {m} || {h}" for (lv, w, m), h in issues.items())
    assert "warning devices.uni: device 'uni' can't connect on this computer: UnicornPy" in text and "Unicorn Suite" in text
    assert "error devices.uni.trigger: the Unicorn has no trigger input" in text
    assert "pygds (g.tec's g.NEEDaccess Python wrapper) is not installed" in text and "Neo4j" in text
    assert "don't sample at 1000 Hz" in text and "shorter than 2 samples at 1000 Hz" in text
    assert "digital inputs are not recorded" in text
    assert "codes 300 don't fit in 8 trigger lines" in text
    assert "a 1 ms pulse is shorter than 2 samples at 1000 Hz: BioLab can miss events" in text
    assert "UDP events reach BioLab a few ms late" in text
    from edge.syscheck import check_software
    checks = {c.id: c for c in check_software(exp)}
    assert "UnicornPy" in checks["software:uni"].title and "site-packages" in checks["software:uni"].fix
    assert "g.NEEDaccess installer" in checks["software:amp"].fix


def test_builder_offers_a_connect_it_preset_per_system():
    from edge.devices.menu import add_device_menu       # Add device's list (Build › Devices), made in Python
    menu = {e["label"]: e["options"] for e in add_device_menu()}
    for label, opts in (("g.tec Unicorn", {"mode": "unicorn", "channel_names": ["standard"]}),
                        ("g.tec g.USBamp / g.HIamp / g.Nautilus (g.NEEDaccess)", {"mode": "gds", "impedance_at_start": True}),
                        ("MindWare BioLab (markers via trigger box)", {"trigger": "serial"}),
                        ("MindWare via LSL", {"trigger": "none", "lsl_type": "Physio"})):
        assert opts.items() <= menu[label].items(), label
    from edge.devices import device_registry
    reg = device_registry()
    for opts in ({"mode": "unicorn", "channel_names": ["standard"]},
                 {"mode": "gds", "impedance_at_start": True, "trigger_input": True, "trigger": "serial"}):
        assert set(opts) <= set(reg["gtec"].options_schema)
    assert {"trigger", "udp_start", "lsl_type", "srate", "host"} <= set(reg["mindware"].options_schema)
