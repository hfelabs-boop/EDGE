"""Tobii Pro and Gazepoint, end to end against protocol-exact stand-ins (no hardware needed).

* ``tests/fakes/gazepoint_server.py``: a TCP server speaking the Open Gaze API v2.0 as its document describes it
  (ACK/NACK, REC fields by ENABLE_SEND_*, USER_DATA, CAL records, TIME restarting after a calibration, TIME_TICK,
  records cut at random byte boundaries);
* ``tests/fakes/tobii_research.py``: the ``tobii_research`` module's names, constants and dictionary shapes (SDK 2.1),
  with a sample pump at the tracker's rate (60-1200 Hz) on its own thread.

Covered: connect, calibrate (good / poor / failed, what the researcher is told), gaze into a real-time session,
markers reaching the tracker's data, clock alignment with drift, a disconnection mid-session, gaze_roi /
gaze_follow on live gaze, signal quality, ``edge test-device``, plug-and-play identification and the
fixation / AOI analysis of the recorded files.
"""

from __future__ import annotations

import csv
import json
import os
import socket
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
from edge.devices.gazepoint import decode_tick_frequency, parse_messages, safe_user_value
from edge.engine import Runner
from edge.events import Marker
from edge.model import Experiment
from edge.runtime import Session

FAKES = Path(__file__).parent / "fakes"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))
from fakes.gazepoint_server import FakeGazepoint  # noqa: E402


# ============================================================================ helpers
@pytest.fixture
def gp():
    servers = []

    def make(**kw):
        s = FakeGazepoint(**kw)
        servers.append(s)
        return s
    yield make
    for s in servers:
        s.stop()


@pytest.fixture
def tobii(monkeypatch):
    """The fake tobii_research, importable like the real one (and gone again after the test)."""
    monkeypatch.syspath_prepend(str(FAKES))
    sys.modules.pop("tobii_research", None)
    import tobii_research as tr
    tr.SIM.reset()
    yield tr
    tr.SIM.connected = True
    sys.modules.pop("tobii_research", None)


def run_session(doc, tmp_path, realtime=True, during=None, size=(1280, 720)):
    exp = Experiment.from_dict(doc, base_dir=tmp_path)
    be = HeadlessBackend(size=size, realtime=realtime)
    logs = []
    sess = Session(exp, be, data_dir=tmp_path / "data", log=lambda *a: logs.append(" ".join(map(str, a))))
    if during:
        threading.Thread(target=during, args=(sess,), daemon=True).start()
    summary = Runner(sess).run()
    return summary, sess, logs


def read_stream(sess, name):
    p = sess.data.root / "streams" / name
    with p.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def gaze_doc(device, routine_s=1.5, calibrate=False, extra=None, monitor=True):
    comps = [
        {"id": "box", "type": "shape", "shape": "rect", "pos": [320, 0], "size": [300, 300], "fill": "red",
         "marker": "box_on"},
        {"id": "cursor", "type": "shape", "shape": "circle", "pos": [0, 0], "radius": 10, "fill": "white"},
        {"id": "follow", "type": "gaze_follow", "target": "cursor"},
        {"id": "roi", "type": "gaze_roi", "target": "box", "dwell": 0.3},
    ]
    doc = {"name": "gaze_e2e",
           "settings": {"window": {"size": [1280, 720], "units": "px",
                                   **({"monitor": {"width_cm": 53, "distance_cm": 60}} if monitor else {})}},
           "devices": [{**device, "calibrate": calibrate}],
           "routines": {"look": {"duration": routine_s, "components": comps}},
           "flow": [{"loop": "trials", "repeats": 2, "children": ["look"]}]}
    if extra:
        doc.update(extra)
    return doc


# ============================================================================ Gazepoint: protocol units
def test_parser_handles_partial_reads_several_records_and_the_documents_quirks():
    # one recv can end inside a tag, the next can hold several records (TCP)
    a, rest = parse_messages('<ACK ID="ENABLE_SEND_DATA" STATE="1" />\r\n<REC CNT="1" TIME="4.99716" />\r\n<REC CN')
    assert [m[0] for m in a] == ["ACK", "REC"] and rest.strip() == "<REC CN"
    b, rest = parse_messages(rest + 'T="2" TIME="5.01366" USER="go left" />\r\n<REC CNT="3" TIME="5.0" />\r\n')
    assert [m[1]["CNT"] for m in b] == ["2", "3"] and b[0][1]["USER"] == "go left" and rest.strip() == ""
    # §4 example: ID with a leading space and CALIB_RESULT values without their closing quote
    c, _ = parse_messages('<CAL ID=" CALIB_START_PT" PT="2" CALX="0.8500" CALY="0.1500" />\r\n'
                          '<CAL ID="CALIB_RESULT" CALX1="0.50000" CALY1="0.50000" LX1="0.50229" LY1="0.50279 LV1="1" '
                          'RX1="0.51467" RY1="0.50870 RV1="1" />\r\n')
    assert c[0][1]["ID"] == "CALIB_START_PT"
    r = c[1][1]
    assert r["LY1"] == "0.50279" and r["LV1"] == "1" and r["RY1"] == "0.50870" and r["RV1"] == "1"


def test_time_tick_frequency_and_user_values():
    assert decode_tick_frequency("4704405731611246592") == 3330093.0      # §3.25 example: a double's bits
    assert decode_tick_frequency("10000000") == 10_000_000.0
    assert decode_tick_frequency("") is None and decode_tick_frequency("0") is None
    assert safe_user_value('a"b<c>') == "a_b_c_"


# ============================================================================ Gazepoint: device
def test_gazepoint_connects_and_identifies(gp):
    srv = gp(unsupported=("ENABLE_SEND_PUPILMM",))
    dev = create_device("gazepoint", "et", {"port": srv.port})
    dev.connect()
    try:
        info = dev.info()
        assert info["product"] == "GP3HD" and info["serial"] == "123456789" and info["api"] == "2.0"
        assert info["time_base"] == "TIME_TICK" and info["rate"] == 150.0 and info["screen"] == "1920x1080"
        assert "PUPILMM" in info["not_available"]            # a NACK for an optional field is not fatal
        sent = "\n".join(srv.received)
        for var in ("ENABLE_SEND_TIME", "ENABLE_SEND_TIME_TICK", "ENABLE_SEND_POG_FIX", "ENABLE_SEND_POG_BEST",
                    "ENABLE_SEND_POG_LEFT", "ENABLE_SEND_POG_RIGHT", "ENABLE_SEND_PUPIL_LEFT",
                    "ENABLE_SEND_PUPIL_RIGHT", "ENABLE_SEND_USER_DATA"):
            assert f'<SET ID="{var}" STATE="1" />' in sent
        assert '<GET ID="TIME_TICK_FREQUENCY" />' in sent
    finally:
        dev.close()


def test_gazepoint_refusals_and_wrong_servers_say_what_to_do(gp):
    srv = gp(unsupported=("ENABLE_SEND_POG_BEST",))
    dev = create_device("gazepoint", "et", {"port": srv.port, "connect_timeout": 1.0})
    with pytest.raises(DeviceError, match="refused ENABLE_SEND_POG_BEST"):
        dev.connect()
    # something else listening on the port: no ACKs
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        dev = create_device("gazepoint", "et", {"port": port, "connect_timeout": 0.5})
        with pytest.raises(DeviceError, match="does not answer like Gazepoint Control"):
            dev.connect()
    finally:
        s.close()
    dev = create_device("gazepoint", "et", {"port": 1, "connect_timeout": 0.3})
    with pytest.raises(DeviceError, match="Is Gazepoint Control running"):
        dev.connect()


@pytest.mark.parametrize("quality, result, valid", [("good", "ok", 9), ("poor", "poor", 7), ("fail", "failed", 0)])
def test_gazepoint_calibration_results(gp, quality, result, valid):
    srv = gp(calibration=quality, doc_quirks=True)
    dev = create_device("gazepoint", "et", {"port": srv.port, "calibration_points": 9})
    dev.connect()
    try:
        res = dev.calibrate(None)
    finally:
        dev.close()
    assert res["result"] == result and res["n_points"] == 9 and res["valid_points"] == valid
    sent = "\n".join(srv.received)
    assert sent.count('ID="CALIBRATE_ADDPOINT"') == 9 and '<SET ID="CALIBRATE_CLEAR" />' in sent
    assert '<SET ID="CALIBRATE_START" STATE="1" />' in sent and '<GET ID="CALIBRATE_RESULT_SUMMARY" />' in sent
    assert '<SET ID="CALIBRATE_SHOW" STATE="0" />' in sent
    assert res["message"].startswith(f"et calibration: {result}")
    if result == "ok":
        assert res["mean_error_deg"] < 0.5 and "gazepoint_average_error" in res
    if result == "poor":
        assert "recalibrate" in res["message"] and "7 of 9 points" in res["message"]
    if result == "failed":
        assert "no usable calibration" in res["message"]


def test_gazepoint_time_joins_up_across_a_calibration_without_time_tick(gp):
    srv = gp(unsupported=("ENABLE_SEND_TIME_TICK",), calibration="good")
    dev = create_device("gazepoint", "et", {"port": srv.port, "calibration_points": 5})
    times = []
    dev.add_sink(lambda d, s, td, ta, v: times.append((td, v[1])))
    dev.connect()
    dev.start()
    time.sleep(0.5)
    dev.calibrate(None)                       # while recording: TIME restarts at 0 on the server (§5.2)
    time.sleep(0.4)
    dev.stop()
    dev.close()
    raw = [t for _, t in times]
    assert any(b < a - 0.2 for a, b in zip(raw, raw[1:]))          # the raw TIME did go back
    dt = [b - a for (a, _), (b, _) in zip(times, times[1:])]
    assert min(dt) > -1e-9 and dev._time_resets == 1                 # EDGE's device time doesn't


def test_gazepoint_markers_land_in_user_data_and_are_cleared(gp):
    srv = gp()
    dev = create_device("gazepoint", "et", {"port": srv.port})
    rows = []
    dev.add_sink(lambda d, s, td, ta, v: rows.append(v[-1]))
    dev.connect()
    dev.start()
    time.sleep(0.3)
    for _ in range(2):                       # the same label twice stays two markers
        dev.send_marker(Marker("stim", 0.0, code=7))
        time.sleep(0.25)
    dev.send_marker(Marker('say "hi" <now>', 0.0))
    time.sleep(0.25)
    dev.stop()
    dev.close()
    runs = [r for i, r in enumerate(rows) if r and (i == 0 or rows[i - 1] != r)]
    assert runs == ["stim", "stim", "say _hi_ _now_"]
    assert {u for _, u in srv.sent_users} == {"stim", "say _hi_ _now_"}


# ============================================================================ Gazepoint: sessions
def test_gazepoint_session_end_to_end(gp, tmp_path):
    srv = gp(calibration="poor", drift_ppm=400)
    srv.look_at = (0.75, 0.5)                # the right half: inside "box" at x=+320 px on a 1280 px window
    doc = gaze_doc({"id": "et", "type": "gazepoint", "options": {"port": srv.port, "calibration_points": 9}},
                   calibrate=True)
    summary, sess, logs = run_session(doc, tmp_path)
    dev = sess.devices["et"]
    # calibration: recorded, logged and a warning of the session
    cal = sess.calibrations[0]
    assert cal["result"] == "poor" and cal["valid_points"] == 7
    assert any("WARNING et calibration: poor" in line for line in logs)
    assert any("et calibration: poor" in w for w in sess.warnings)
    # gaze_roi saw the live gaze and the dwell ended... the ROI completed; gaze_follow moved the cursor
    trials = [json.loads(line) for line in (sess.data.root / "trials.jsonl").read_text().splitlines()]
    assert len(trials) == 2 and all(t["roi.entered"] == 1 and t["roi.completed"] == 1 for t in trials)
    assert all(0.0 <= t["roi.first_entry"] < 0.2 for t in trials)
    # the recorded stream: aligned, with the markers in USER, every sample kept
    rows = read_stream(sess, "et.gaze.csv")
    assert len(rows) > 150 * 2.5 * 0.8
    users = [u for r in rows if r["USER"] for u in r["USER"].split("|")]
    assert "box_on" in users and "session_start" in users
    assert {"box_on", "session_start", "roi.enter"} <= {x for _, u in srv.sent_users for x in u.split("|")}
    lag = sorted(float(r["arrival_time"]) - float(r["time"]) for r in rows)
    assert -0.002 < lag[len(lag) // 2] < 0.02          # aligned time ≈ arrival (local TCP), despite 400 ppm drift
    cm = json.loads((sess.data.root / "session.json").read_text())
    assert cm["calibrations"][0]["result"] == "poor"
    # signal quality from the live data
    q = dev.quality()["gaze"]
    assert q["kind"] == "gaze" and q["validity_pct"] > 80 and q["status"] in ("ok", "warn")
    assert not summary.get("errors")


def test_gazepoint_disconnection_mid_session_keeps_the_data(gp, tmp_path):
    srv = gp()

    def unplug(sess):
        time.sleep(1.2)
        srv.drop()

    doc = gaze_doc({"id": "et", "type": "gazepoint", "options": {"port": srv.port}}, routine_s=1.2)
    summary, sess, logs = run_session(doc, tmp_path, during=unplug)
    msg = next(e for e in summary["errors"] if "connection to Gazepoint Control was lost" in e)
    assert "samples recorded until then are kept" in msg and "Gazepoint Control is still running" in msg
    assert any("connection to Gazepoint Control was lost" in line for line in logs)
    rows = read_stream(sess, "et.gaze.csv")
    assert len(rows) > 100 and len(trials_of(sess)) == 2          # the session ran to its end
    assert not any("marker" in e and "failed" in e for e in summary["errors"])   # no error per later marker
    assert sess.devices["et"].latest_gaze() is None                # gaze items don't react to a stale position


def trials_of(sess):
    return [json.loads(line) for line in (sess.data.root / "trials.jsonl").read_text().splitlines()]


def test_gazepoint_fixation_and_aoi_analysis_on_the_recording(gp, tmp_path):
    from edge.analysis.gaze import aoi_report, fixations
    srv = gp()
    srv.look_at = (0.75, 0.5)
    summary, sess, _ = run_session(gaze_doc({"id": "et", "type": "gazepoint", "options": {"port": srv.port}}),
                                   tmp_path)
    fx = fixations(sess.data.root)
    assert fx["fixations"] >= 2 and fx["stream"].startswith("et")
    assert all(abs(r["x"] - 320) < 40 and abs(r["y"]) < 40 for r in fx["fixation_rows"])
    aoi = aoi_report(sess.data.root)
    box = [r for r in aoi["trial_rows"] if r["aoi"] in ("box", "roi")]
    assert box and all(r["fixated"] == 1 for r in box)


# ============================================================================ Tobii: connection
def test_tobii_connects_and_validates_frequency(tobii):
    tobii.SIM.reset(model="Tobii Pro Spark")
    dev = create_device("tobii", "et", {})
    dev.connect()
    assert dev.info()["model"] == "Tobii Pro Spark" and dev.srate == 60.0
    assert dev.info()["display_area_mm"] == "530x300.7"
    dev.close()
    with pytest.raises(DeviceError, match=r"can't sample at 120 Hz; it offers 60 Hz"):
        create_device("tobii", "et", {"frequency": 120}).connect()
    tobii.SIM.reset(model="Tobii Pro Spectrum")
    dev = create_device("tobii", "et", {"frequency": 600})
    dev.connect()
    assert dev.srate == 600.0
    dev.close()


def test_tobii_not_found_and_sdk_missing_messages(tobii, monkeypatch):
    tobii.SIM.reset(present=False)
    with pytest.raises(DeviceError) as e:
        create_device("tobii", "et", {}).connect()
    assert "no Tobii Pro eye tracker found" in str(e.value) and "Eye Tracker 4C, 5, 5L" in str(e.value)
    tobii.SIM.reset()
    with pytest.raises(DeviceError, match="no Tobii eye tracker with serial X"):
        create_device("tobii", "et", {"serial": "X"}).connect()
    with pytest.raises(DeviceError, match="cannot connect to the Tobii eye tracker at tobii-prp://nope"):
        create_device("tobii", "et", {"address": "tobii-prp://nope"}).connect()
    monkeypatch.setitem(sys.modules, "tobii_research", None)
    with pytest.raises(DeviceError, match="pip install tobii-research"):
        create_device("tobii", "et", {}).connect()


def test_tobii_license(tobii, tmp_path):
    tobii.SIM.reset(license_needed=True)
    dev = create_device("tobii", "et", {})
    dev.connect()
    with pytest.raises(DeviceError, match="needs a license: set license_file"):
        dev.start()
    bad = tmp_path / "bad.lic"
    bad.write_bytes(b"nope")
    with pytest.raises(DeviceError, match="rejected the license \\(license_invalid_serial_number\\)"):
        create_device("tobii", "et", {"license_file": str(bad)}).connect()
    good = tmp_path / "good.lic"
    good.write_bytes(b"VALID-" + tobii.SIM.serial.encode())
    dev = create_device("tobii", "et", {"license_file": str(good)})
    dev.connect()
    dev.start()
    time.sleep(0.1)
    dev.stop()
    assert dev.n_samples["gaze"] > 0
    dev.close()


# ============================================================================ Tobii: calibration
@pytest.mark.parametrize("quality, result", [("good", "ok"), ("poor", "poor"), ("fail", "failed"),
                                             ("left_only", "partial"), ("busy", "failed")])
def test_tobii_calibration_results(tobii, tmp_path, quality, result):
    tobii.SIM.reset(calibration=quality)
    doc = gaze_doc({"id": "et", "type": "tobii"}, routine_s=0.2, calibrate=True)
    summary, sess, logs = run_session(doc, tmp_path, realtime=False)
    cal = sess.calibrations[0]
    assert cal["result"] == result, cal
    if result == "ok":
        assert cal["valid_points"] == 5 and cal["mean_error_deg"] < 0.5
        assert not any("calibration" in w for w in sess.warnings)
    else:
        assert any(f"et calibration: {result}" in w for w in sess.warnings)
    if quality == "poor":
        assert cal["valid_points"] == 4 and "4 of 5 points" in cal["message"]
    if quality == "busy":
        assert "Eye Tracker Manager or another program" in cal["message"]
    if quality == "left_only":
        assert cal["eye"] == "left" and "only one eye" in cal["message"]


def test_tobii_calibration_can_be_escaped(tobii, tmp_path):
    exp = Experiment.from_dict(gaze_doc({"id": "et", "type": "tobii"}, routine_s=0.2), base_dir=tmp_path)
    be = HeadlessBackend(size=(1280, 720))
    sess = Session(exp, be, data_dir=tmp_path / "data", log=lambda *a: None)
    dev = create_device("tobii", "et", {})
    dev.session = sess
    dev.connect()
    be.open({"size": [1280, 720]})
    be.check_escape = lambda: True
    res = dev.calibrate(sess)
    assert res["result"] == "aborted" and "previous (or default) calibration" in res["message"]
    dev.close()


# ============================================================================ Tobii: sessions
def test_tobii_1200_hz_session_end_to_end(tobii, tmp_path):
    """1200 Hz into a real-time session: every sample recorded, the frame loop unaffected, markers stamped,
    drift fitted, gaze items driven by the live gaze."""
    tobii.SIM.reset(model="Tobii Pro Spectrum", frequency=1200, drift_ppm=300)
    tobii.SIM.look_at = (0.75, 0.5)
    doc = gaze_doc({"id": "et", "type": "tobii", "options": {"frequency": 1200}}, routine_s=1.5)
    summary, sess, logs = run_session(doc, tmp_path)
    rows = read_stream(sess, "et.gaze.csv")
    dur = float(rows[-1]["time"]) - float(rows[0]["time"])
    assert abs(len(rows) / dur - 1200) < 60
    # no gaps: consecutive system_time_stamps 833 µs apart
    st = [int(r["system_time_stamp"]) for r in rows]
    gaps = [b - a for a, b in zip(st, st[1:])]
    assert max(gaps) < 2000 and statistics.median(gaps) in range(830, 838)
    # the frame loop kept its rate
    iv = [float(r["interval_ms"]) for r in csv.DictReader((sess.data.root / "frames.csv").open()) if r["interval_ms"]]
    assert statistics.median(iv) == pytest.approx(1000 / 60, abs=1.5) and sess.dropped_frames <= 3
    # markers in the marker column, near their event times
    marked = [r for r in rows if r["marker"]]
    assert any("box_on" in r["marker"] for r in marked)
    events = [json.loads(line) for line in (sess.data.root / "events.jsonl").read_text().splitlines()]
    box_on = [e["time"] for e in events if e["label"] == "box_on"]
    first = [float(r["time"]) for r in marked if "box_on" in r["marker"]]
    assert all(min(abs(f - b) for b in box_on) < 0.02 for f in first)
    # clock: the 300 ppm drift is fitted; the aligned time is the sample time (3 ms before arrival)
    model = json.loads((sess.data.root / "session.json").read_text())["devices"]["et"]["clock_model"]
    assert model["method"] == "roundtrip-linear" and abs(model["slope"] * (1 + 300e-6) - 1) < 2e-5
    lag = statistics.median(float(r["arrival_time"]) - float(r["time"]) for r in rows)
    assert 0.002 < lag < 0.012
    sync = read_stream(sess, "et.time_sync.csv")
    assert sync and {"system_request_time_stamp", "device_time_stamp"} <= set(sync[0])
    trials = trials_of(sess)
    assert all(t["roi.completed"] == 1 for t in trials)
    q = sess.devices["et"].quality()["gaze"]
    assert q["status"] in ("ok", "warn") and q["validity_pct"] > 85 and q["left_pct"] > 85
    assert not summary.get("errors")


def test_tobii_frame_loop_cost_is_small(tobii):
    """The gaze callback is what runs 1200 times a second: keep it cheap (well under 5 % of one core)."""
    tobii.SIM.reset(frequency=1200)
    dev = create_device("tobii", "et", {"frequency": 1200})
    dev.connect()
    from fakes.tobii_research import _gaze_sample
    import random
    rng = random.Random(1)
    samples = [_gaze_sample(tobii.SIM.system_us() + i * 833, rng) for i in range(2400)]
    dev.add_sink(lambda *a: None)
    t0 = time.perf_counter()
    for s in samples:
        dev._on_gaze(s)
    per_sample = (time.perf_counter() - t0) / len(samples)
    assert per_sample * 1200 < 0.05, f"{per_sample * 1e6:.1f} µs per sample"
    dev.close()


def test_tobii_disconnection_mid_session(tobii, tmp_path):
    def unplug(sess):
        time.sleep(1.0)
        tobii.SIM.disconnect()
        time.sleep(0.5)
        tobii.SIM.reconnect()

    doc = gaze_doc({"id": "et", "type": "tobii"}, routine_s=1.2)
    summary, sess, logs = run_session(doc, tmp_path, during=unplug)
    errs = "\n".join(summary["errors"])
    assert "connection was lost" in errs and "recorded until then are kept" in errs and "came back" in errs
    assert any("connection was lost" in line for line in logs)
    rows = read_stream(sess, "et.gaze.csv")
    st = [int(r["system_time_stamp"]) for r in rows]
    assert max(b - a for a, b in zip(st, st[1:])) > 300_000          # the gap is there, the rest is kept
    assert len(trials_of(sess)) == 2


def test_tobii_fixation_and_aoi_analysis_on_the_recording(tobii, tmp_path):
    from edge.analysis.gaze import aoi_report, fixations
    tobii.SIM.reset(frequency=300, model="Tobii Pro Spectrum")
    tobii.SIM.look_at = (0.75, 0.5)
    summary, sess, _ = run_session(gaze_doc({"id": "et", "type": "tobii", "options": {"frequency": 300}}), tmp_path)
    fx = fixations(sess.data.root)
    assert fx["fixations"] >= 2 and 250 < fx["srate"] < 350
    assert all(abs(r["x"] - 320) < 40 and abs(r["y"]) < 40 for r in fx["fixation_rows"])
    aoi = aoi_report(sess.data.root)
    assert all(r["fixated"] == 1 for r in aoi["trial_rows"] if r["aoi"] in ("box", "roi"))


def test_tobii_external_signal(tobii):
    dev = create_device("tobii", "et", {"external_signal": True})
    got = []
    dev.add_sink(lambda d, s, td, ta, v: got.append((s, v)) if s == "external" else None)
    dev.connect()
    dev.start()
    tobii.SIM.pulse(1)
    dev.stop()
    dev.close()
    assert [v[2] for _, v in got] == [255, 1]
    assert got[0][1][3] == tobii.EXTERNAL_SIGNAL_CHANGE_TYPE_INITIAL_VALUE


# ============================================================================ edge test-device, plug and play
def _cli(args, env_extra=None, timeout=60):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(FAKES)]), **(env_extra or {})}
    return subprocess.run([sys.executable, "-m", "edge", *args], capture_output=True, text=True, env=env,
                          timeout=timeout, cwd=str(ROOT))


def test_edge_test_device_with_both_trackers(gp, tmp_path):
    srv = gp()
    exp = tmp_path / "exp.yaml"
    exp.write_text(yaml.safe_dump({"name": "t", "devices": [
        {"id": "gp", "type": "gazepoint", "options": {"port": srv.port}},
        {"id": "tobii", "type": "tobii"}],
        "routines": {"r": {"duration": 0.1, "components": []}}, "flow": ["r"]}))
    r = _cli(["test-device", str(exp), "--seconds", "2"],
             {"EDGE_FAKE_TOBII": json.dumps({"model": "Tobii Pro Fusion", "frequency": 250})})
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "product: GP3HD" in out and "stream gaze: " in out and "(nominal 150)" in out
    assert "stream gaze: the test marker came back" in out
    assert "model: Tobii Pro Fusion" in out and "(nominal 250)" in out
    assert out.count("signal quality gaze:") == 2


def test_edge_test_device_explains_a_missing_tracker(tmp_path):
    exp = tmp_path / "exp.yaml"
    exp.write_text(yaml.safe_dump({"name": "t", "devices": [{"id": "tobii", "type": "tobii"}],
                                   "routines": {"r": {"duration": 0.1, "components": []}}, "flow": ["r"]}))
    r = _cli(["test-device", str(exp), "--seconds", "1"], {"EDGE_FAKE_TOBII": json.dumps({"present": False})})
    assert r.returncode == 1 and "no Tobii Pro eye tracker found" in r.stdout and "not supported" in r.stdout


def test_plug_and_play_identifies_both_trackers(gp, tobii):
    from edge import hotplug
    from edge.hardware_db import identify
    srv = gp(product="GP3HD")
    items = hotplug.list_gazepoint(port=srv.port)
    assert items and items[0]["name"] == "Gazepoint GP3 HD" and items[0]["serial_number"] == "123456789"
    ident = identify(items[0])
    assert ident["entry"] == "gazepoint_tracker" and ident["certainty"] == "sure"
    assert ident["name"] == "Gazepoint GP3 HD eye tracker (Gazepoint Control)"
    assert ident["offers"][0]["device"] == {"type": "gazepoint", "id": "eyetracker",
                                            "options": {"host": "127.0.0.1", "port": srv.port}}
    # a port that is open but not Gazepoint Control still shows up, as "probably"
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        other = hotplug.list_gazepoint(port=s.getsockname()[1], timeout=0.2)
        assert other and identify(other[0])["certainty"] == "probably"
    finally:
        s.close()
    tobii.SIM.reset(model="Tobii Pro Spark", serial="TPSP1-1")
    found = hotplug.list_tobii()
    assert found == [{"kind": "tobii", "name": "Tobii Pro Spark", "model": "Tobii Pro Spark",
                      "serial_number": "TPSP1-1", "address": "tobii-prp://TPSP1-1"}]
    ident = identify(found[0])
    assert ident["entry"] == "tobii" and ident["certainty"] == "sure"
    assert ident["name"] == "Tobii Pro Spark eye tracker"
    assert ident["offers"][0]["device"]["options"] == {"address": "tobii-prp://TPSP1-1"}
    pres = hotplug.presence([{"id": "et", "type": "tobii", "options": {"serial": "TPSP1-1"}}], found)
    assert pres["et"]["state"] == "connected"
    # a Gazepoint Control on another port than 4242: looked for on that port (the scan only sees 4242)
    pres = hotplug.presence([{"id": "gp", "type": "gazepoint", "options": {"port": srv.port}},
                             {"id": "off", "type": "gazepoint", "options": {"port": 1}}], [])
    assert pres["gp"]["state"] == "connected" and pres["gp"]["label"] == "Gazepoint GP3 HD"
    assert pres["off"] == {"state": "missing", "detail": "Gazepoint Control is not running (nothing answers on port 1)"}


def test_device_test_results_stay_valid_json_when_the_eyes_are_lost(tobii):
    """A Tobii sample without eyes is NaN; the builder's Test this device must still get valid JSON."""
    from edge.devtest import test_device
    tobii.SIM.reset(tracking=False)
    r = test_device("tobii", "et", {}, seconds=0.6)
    assert r["connected"] and r["streams"]["gaze"]["first"][2] is None
    json.dumps(r, allow_nan=False)
    assert "signal quality gaze: 0 % valid" in " ".join(r["messages"])


# ============================================================================ calibration in the flow, full screen
@pytest.mark.parametrize("quality, tries", [("good", 1), ("poor", 3)])
def test_calibration_is_repeated_until_good_as_documented(tobii, tmp_path, quality, tries):
    tobii.SIM.reset(calibration=quality)
    doc = {"name": "calib_loop", "settings": {"window": {"size": [1280, 720], "units": "px"}},
           "devices": [{"id": "et", "type": "tobii"}],
           "routines": {"calibration": {"components": [{"id": "cal", "type": "calibrate"}]},
                        "look": {"duration": 0.2, "components": []}},
           "flow": [{"loop": "calibrating", "repeats": 3, "stop_if": "$cal.result == 'ok'",
                     "children": ["calibration"]}, "look"]}
    exp = Experiment.from_dict(doc, base_dir=tmp_path)
    assert not [i for i in exp.validate() if i.level == "error"]
    summary, sess, _ = run_session(doc, tmp_path, realtime=False)
    assert len(sess.calibrations) == tries
    assert [t.get("cal.result") for t in trials_of(sess) if "cal.result" in t] == (["ok"] if tries == 1 else ["poor"] * 3)


def test_a_windowed_session_is_told_gaze_wont_match(tobii, tmp_path):
    exp = Experiment.from_dict(gaze_doc({"id": "et", "type": "tobii"}), base_dir=tmp_path)
    be = HeadlessBackend(size=(1280, 720))
    logs = []
    sess = Session(exp, be, data_dir=tmp_path / "data", log=logs.append)
    be.name = "pyglet"                      # as in a real session with a window
    dev = create_device("tobii", "et", {})
    dev.session = sess
    dev.connect()
    dev.close()
    assert any("runs in a window" in w and "fullscreen: true" in w for w in sess.warnings)
    assert any("WARNING" in line and "runs in a window" in line for line in logs)
    sess.warnings.clear()
    sess.settings["window"]["fullscreen"] = True
    dev = create_device("tobii", "et", {})
    dev.session = sess
    dev.connect()
    dev.close()
    assert not sess.warnings
