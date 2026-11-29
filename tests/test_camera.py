"""Cameras: the simulated camera in Test runs, a fake capture backend (frame timing, dropped frames, busy and missing
cameras), the files (video, frames.csv on the master clock, markers.csv), per-trial frame ranges, the session
report, the export tables, validation, plug and play with fake providers, the Try-it upload behind the guard, the
device test and the support bundle (never any video). FFmpeg's test picture exercises the FFmpeg backend end to end
when /usr/bin/ffmpeg is there."""

import base64
import csv
import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from edge import camera as cam
from edge import hardware_db, hotplug
from edge.devices import DeviceError, create_device
from edge.model import Experiment

from tests.conftest import run_headless

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv(hotplug.FAKE_ENV, raising=False)
    monkeypatch.setattr(cam, "PROVIDERS", {})          # no real camera listing in tests
    hardware_db._user_cache["key"] = None


def doc(options=None, consent=True, flow_extra=None):
    routines = {"trial": {"components": [{"id": "s", "type": "text", "text": "$word", "duration": 0.5,
                                          "marker": "$f'stim_{word}'"}]},
                "pause": {"components": [{"id": "p", "type": "text", "text": "+", "duration": 0.3}]}}
    flow = []
    if consent:
        routines["consent"] = {"components": [{"id": "c", "type": "text", "text": "ok?", "duration": 0.2}]}
        flow.append("consent")
    flow.append({"loop": "trials", "conditions": [{"word": "a"}, {"word": "b"}, {"word": "c"}],
                 "children": ["trial", "pause"]})
    return {"name": "camtest", "settings": {"window": {"size": [400, 300]}},
            "devices": [{"id": "face", "type": "camera", "options": {"fps": 30, **(options or {})}}],
            "routines": routines, "flow": flow + (flow_extra or [])}


def frames(root, did="face"):
    with (Path(root) / "video" / f"{did}.frames.csv").open(newline="") as f:
        return list(csv.DictReader(f))


def read_csv(p):
    with Path(p).open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


# ============================================================================ pictures
def test_synthetic_pictures_move_and_carry_their_time():
    a, b = cam.synthetic_frame(160, 120, 0.0), cam.synthetic_frame(160, 120, 0.5)
    assert len(a) == 160 * 120 * 3 and a != b                     # the pattern moves
    c = bytearray(a)
    cam.burn_time(c, 160, 120, 12.345, 7)
    assert c != a                                                  # the time is burned in
    m = cam.mirror_rgb(bytes(c), 160, 120)
    assert m != bytes(c) and cam.mirror_rgb(m, 160, 120) == bytes(c)
    small, w, h = cam.downscale(bytes(c), 160, 120, 80)
    assert (w, h) == (80, 60) and len(small) == w * h * 3
    png = cam.png_rgb(160, 120, bytes(c))
    assert png.startswith(b"\x89PNG") and b"IEND" in png


def test_plain_python_avi_is_a_real_video(tmp_path):
    from edge.video import video_info
    w = cam.PngAviWriter(tmp_path / "x.avi", 64, 48, 25)
    for i in range(12):
        w.write(bytes(cam.synthetic_frame(64, 48, i / 25)))
    w.close()
    info = video_info(tmp_path / "x.avi")
    assert info["format"] == "avi" and info["frames"] == 12 and info["fps"] == 25 and (info["width"], info["height"]) == (64, 48)
    if FFPROBE:
        out = subprocess.run([FFPROBE, "-v", "error", "-count_frames", "-show_entries", "stream=codec_name,nb_read_frames",
                              "-of", "json", str(tmp_path / "x.avi")], capture_output=True, text=True).stdout
        st = json.loads(out)["streams"][0]
        assert st["codec_name"] == "png" and int(st["nb_read_frames"]) == 12


def test_device_strings():
    assert cam.parse_device("") == ("index", 0) and cam.parse_device(2) == ("index", 2) and cam.parse_device("1") == ("index", 1)
    assert cam.parse_device("rtsp://u:p@10.0.0.5/s1")[0] == "url" and cam.parse_device("/dev/video2") == ("path", "/dev/video2")
    assert cam.parse_device("Logitech C920") == ("name", "Logitech C920")
    assert cam.redact_url("rtsp://admin:secret@10.0.0.5:554/s1") == "rtsp://admin:•••@10.0.0.5:554/s1"
    a = cam.ffmpeg_input_args("rtsp://cam/s", 640, 480, 30)
    assert a[:2] == ["-rtsp_transport", "tcp"] and a[-1] == "rtsp://cam/s"
    assert cam.ffmpeg_input_args(0, 640, 480, 30, platform="linux")[-1] == "/dev/video0"
    assert cam.ffmpeg_input_args("1", 640, 480, 30, platform="darwin")[-1] == "1:none"
    assert cam.ffmpeg_input_args("Integrated Camera", 640, 480, 30, platform="win32")[-1] == "video=Integrated Camera"


# ============================================================================ the simulated camera in a Test run
@pytest.mark.parametrize("plain", [True, False])
def test_test_run_films_with_the_simulated_camera(tmp_path, monkeypatch, plain):
    if plain:            # neither FFmpeg nor OpenCV: the plain-Python AVI
        monkeypatch.setattr(cam, "ffmpeg_path", lambda: None)
        monkeypatch.setattr(cam, "have_opencv", lambda: False)
    elif not FFMPEG:
        pytest.skip("no ffmpeg")
    summary, session, _ = run_headless(doc({"marker_overlay": True}), tmp_path, simulate=True)
    root = Path(session.data.root)
    info = summary["devices"]["face"]["info"]
    assert summary["simulated_devices"] == {"face": "sim_camera"} and info["simulated"]
    video = root / info["file"]
    assert video.exists() and video.suffix == (".avi" if plain else ".mp4") and info["codec"] == ("png" if plain else "h264")
    rows = frames(root)
    assert len(rows) == info["frames"] > 30 and info["dropped"] == 0 and info["fps_measured"] == pytest.approx(30, abs=0.01)
    t = [float(r["master_time"]) for r in rows]
    assert all(abs((b - a) - 1 / 30) < 1e-5 for a, b in zip(t, t[1:]))         # every frame, on the master clock
    assert [int(r["frame"]) for r in rows] == list(range(len(rows)))
    assert {r["screen"] for r in rows} == {"consent", "trial", "pause"}
    # the stream in streams/, session.json says video was recorded
    assert summary["devices"]["face"]["streams"]["camera"]["samples"] == len(rows)
    assert (root / "streams" / "face.camera.csv").exists()
    assert summary["video"]["recorded"] and summary["video"]["cameras"] == ["face"] and "personal data" in summary["video"]["note"]
    # markers: each one with the first frame at or after it
    marks = read_csv(root / "video" / "face.markers.csv")
    stim = [m for m in marks if m["label"].startswith("stim_")]
    assert [m["label"] for m in stim] == ["stim_a", "stim_b", "stim_c"]
    for m in stim:
        f = int(m["frame"])
        assert t[f] >= float(m["master_time"]) - 1e-6 and (f == 0 or t[f - 1] < float(m["master_time"]))
    # the video holds as many frames as frames.csv says
    if FFPROBE:
        out = subprocess.run([FFPROBE, "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames",
                              "-of", "csv=p=0", str(video)], capture_output=True, text=True).stdout.strip()
        assert int(out) == len(rows)
    # per-trial frame ranges: the frames of each screen run are the ones between its start and end
    tf = read_csv(root / "video" / "trial_frames.csv")
    trials = [json.loads(x) for x in (root / "trials.jsonl").read_text().splitlines()]
    assert len(tf) == len(trials)
    for row, tr in zip(tf, trials):
        assert row["screen"] == tr["routine"]
        lo, hi = int(row["first_frame"]), int(row["last_frame"])
        t0, t1 = tr["routine_start"], tr["routine_start"] + tr["routine_duration"]
        assert t0 - 1e-6 <= t[lo] and t[hi] < t1 and int(row["frames"]) == hi - lo + 1
        assert lo == 0 or t[lo - 1] < t0
    trial_rows = [r for r in tf if r["screen"] == "trial"]
    assert [r["trial"] for r in trial_rows] == ["0", "1", "2"] and all(r["loop"] == "trials" for r in trial_rows)
    # the manifest, the data dictionary and the README
    man = read_csv(root / "video" / "manifest.csv")
    assert len(man) == 1 and man[0]["device"] == "face" and int(man[0]["frames"]) == len(rows)
    dd = read_csv(root / "data_dictionary.csv")
    assert any(r["column"] == "video/face.frames.csv: master_time" and r["group"] == "camera" for r in dd)
    assert "video/" in (root / "README.txt").read_text() and "PERSONAL DATA" in (root / "README.txt").read_text()


def test_only_during_chosen_screens(tmp_path):
    summary, session, _ = run_headless(doc({"screens": ["trial"]}), tmp_path, simulate=True)
    root = Path(session.data.root)
    rows = frames(root)
    assert {r["screen"] for r in rows} == {"trial"}
    assert 3 * 0.5 * 30 - 4 <= len(rows) <= 3 * 0.5 * 30 + 4              # three half-second screens at 30 frames/s
    assert summary["devices"]["face"]["info"]["dropped"] == 0                # the pauses between are not dropped frames
    assert summary["devices"]["face"]["streams"]["camera"]["srate"] == 0      # (so the monitor doesn't call it silent)


def test_session_report_has_a_cameras_section(tmp_path):
    from edge.report import analyze_session, format_report
    _, session, _ = run_headless(doc(), tmp_path, simulate=True)
    rep = analyze_session(session.data.root)
    assert rep["cameras"]["face"]["frames"] > 0 and rep["cameras"]["face"]["fps_requested"] == 30
    text = format_report(rep)
    assert "Cameras (video of the participant: personal data)" in text and "face:" in text and "[simulated]" in text
    assert "OK:" in "\n".join(rep["verdict"])
    # a camera that recorded too slowly or dropped frames is a warning
    meta = json.loads((Path(session.data.root) / "session.json").read_text())
    meta["devices"]["face"]["info"].update(simulated=False, fps_measured=21.0, dropped=40, dropped_pct=5.0)
    (Path(session.data.root) / "session.json").write_text(json.dumps(meta))
    v = "\n".join(analyze_session(session.data.root)["verdict"])
    assert "recorded 21 frames/s, not the 30 asked for" in v and "dropped 40 frames" in v


def test_export_tables_across_sessions(tmp_path):
    from edge.cli import main
    run_headless(doc(), tmp_path, simulate=True)
    run_headless(doc(), tmp_path, simulate=True)
    data = tmp_path / "data"
    assert main(["export", str(data), "--formats", "csv", "--video-manifest", "--include-dry-runs"]) == 0
    man = read_csv(data / "exports" / "video_manifest.csv")
    assert len(man) == 2 and all(Path(r["path"]).exists() for r in man)
    tf = read_csv(data / "exports" / "video_trial_frames.csv")
    assert len({r["session_folder"] for r in tf}) == 2 and all(r["first_frame"] != "" for r in tf)


# ============================================================================ a fake capture backend
class FakeCapture(cam.Capture):
    """Pictures with set intervals on a fake clock: a gap of 4 periods = 3 dropped frames."""
    name = "fake"

    def __init__(self, clock, intervals, go):
        super().__init__(0, 32, 24, 30)
        self.clock, self.intervals, self.go, self.i = clock, list(intervals), go, 0

    def read(self):
        if self.i == 0:
            self.i = 1
            return bytes(32 * 24 * 3), None            # the first picture (connect waits for it)
        self.go.wait(5)
        if not self.intervals:
            time.sleep(0.01)
            return None
        self.clock.t += self.intervals.pop(0)
        self.i += 1
        return bytes([self.i % 256]) * (32 * 24 * 3), self.i / 30


class FakeClock:
    t = 100.0

    def __call__(self):
        return self.t


def fake_session(tmp_path, did="face"):
    return SimpleNamespace(data=SimpleNamespace(root=tmp_path, streams={(did, "camera"): object()}),
                           backend=SimpleNamespace(name="headless"), monitor=None, current_screen="trial")


def test_frame_timing_and_dropped_frames_with_a_fake_backend(tmp_path, monkeypatch):
    clock, go = FakeClock(), threading.Event()
    intervals = [1 / 30] * 10 + [4 / 30] + [1 / 30] * 9
    monkeypatch.setattr(cam, "make_capture", lambda *a, **k: FakeCapture(clock, intervals, go))
    monkeypatch.setattr(cam, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(cam, "have_opencv", lambda: False)
    dev = create_device("camera", "face", {"fps": 30, "preview": False}, clock=clock)
    dev.session = fake_session(tmp_path)
    got = []
    dev.add_sink(lambda d, s, t_dev, t_arr, v: got.append((t_arr, v)))
    dev.connect()
    assert dev.width == 32 and dev.streams["camera"].srate == 30
    dev.start()
    dev.poll()
    go.set()
    deadline = time.time() + 5
    while time.time() < deadline and dev.frames_live < 20:
        time.sleep(0.01)
    time.sleep(0.05)
    dev.stop()
    dev.close()
    info = dev.info()
    assert info["frames"] == 20 and info["dropped"] == 3 and info["dropped_pct"] == pytest.approx(13.04, abs=0.01)
    assert info["fps_measured"] == pytest.approx(19 / (22 / 30), abs=0.01)
    rows = frames(tmp_path)
    assert len(rows) == 20 and rows[10]["camera_time"] and float(rows[10]["master_time"]) - float(rows[9]["master_time"]) \
        == pytest.approx(4 / 30, abs=1e-5)
    assert len(got) == 20 and got[0][1][0] == 0 and all(r["screen"] == "trial" for r in rows)
    assert (tmp_path / "video" / "face.avi").exists()
    assert any("stopped sending pictures" in e for e in dev.errors)      # the fake camera "unplugged" at the end


def test_the_encoder_falling_behind_drops_frames_and_says_so(tmp_path, monkeypatch):
    gate = threading.Event()

    class Slow(cam.VideoWriter):
        codec, path = "slow", tmp_path / "video" / "x.avi"

        def write(self, rgb):
            gate.wait(5)

    monkeypatch.setattr(cam, "open_writer", lambda *a, **k: Slow())
    rec = cam.Recorder(tmp_path / "video", "face", 30, max_queue=3)
    ok = [rec.put(cam.Frame(i, 100 + i / 30, None, b"\0" * 12, 2, 2)) for i in range(10)]
    assert ok.count(False) >= 5 and rec.queue_drops == ok.count(False)
    gate.set()
    st = rec.close()
    assert st["queue_drops"] == rec.queue_drops and st["frames"] == 10 - rec.queue_drops


def test_busy_and_missing_cameras_say_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(cam, "PROVIDERS", {"fake": lambda: [{"kind": "camera", "name": "Integrated Camera", "index": 0,
                                                              "device": "/dev/video0"}]})
    assert cam.classify_error("[video4linux2] ioctl(VIDIOC_STREAMON): Device or resource busy") == "busy"
    e = cam.error_for(0, "/dev/video0: Device or resource busy")
    assert "busy" in str(e) and "another program" in str(e)
    e = cam.error_for("/dev/video7", "/dev/video7: No such file or directory")
    assert "can't find the camera “/dev/video7”" in str(e) and "/dev/video0 (Integrated Camera)" in str(e)
    e = cam.error_for("rtsp://u:pw@10.1.1.1/s", "Connection refused")
    assert "doesn't answer" in str(e) and "pw" not in str(e)

    class Busy(cam.Capture):
        def open(self):
            raise cam.CameraError(cam.busy_message(0))
    monkeypatch.setattr(cam, "make_capture", lambda *a, **k: Busy(0, 64, 48, 30))
    with pytest.raises(DeviceError, match="busy"):
        create_device("camera", "face", {}).connect()
    # in a session: a required camera that can't be opened stops the session before it starts, saying why
    with pytest.raises(Exception, match="device .face. \\(camera\\) failed to connect: camera 0 .* is busy"):
        run_headless(doc(), tmp_path)
    assert not (tmp_path / "data").exists() or not any((tmp_path / "data").iterdir())

    monkeypatch.setattr(cam, "make_capture", lambda *a, **k: (_ for _ in ()).throw(
        cam.CameraError(cam.missing_message(3))))
    with pytest.raises(DeviceError, match="can't find camera 3.*Integrated Camera"):
        create_device("camera", "face", {"device": 3}).connect()


def test_nothing_installed_says_how_to_install(monkeypatch):
    monkeypatch.setattr(cam, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(cam, "have_opencv", lambda: False)
    with pytest.raises(cam.CameraError, match=r"edge-experiments\[camera\]"):
        cam.make_capture(0, 640, 480, 30)
    from edge.devices import device_registry
    ok, why = device_registry()["camera"].available()
    assert not ok and "ffmpeg" in why.lower()
    assert device_registry()["sim_camera"].available() == (True, "")


def test_turned_off_cameras_refuse_to_film(monkeypatch):
    from edge import features
    features.set_feature("cameras", False)
    with pytest.raises(DeviceError, match="Cameras \\(video\\) is turned off"):
        create_device("camera", "face", {}).connect()
    assert hotplug.list_cameras() == []


# ============================================================================ FFmpeg end to end (its test picture)
@pytest.mark.skipif(not FFMPEG, reason="no ffmpeg")
def test_ffmpeg_backend_end_to_end(tmp_path):
    d = doc({"device": "lavfi:testsrc", "backend": "ffmpeg", "width": 160, "height": 120, "fps": 30})
    summary, session, _ = run_headless(d, tmp_path, realtime=True)
    root = Path(session.data.root)
    info = summary["devices"]["face"]["info"]
    assert info["backend"] == "ffmpeg" and not info.get("simulated") and (info["width"], info["height"]) == (160, 120)
    rows = frames(root)
    t = [float(r["master_time"]) for r in rows]
    assert len(rows) == info["frames"] and len(rows) > 30 and all(b > a for a, b in zip(t, t[1:]))
    assert 20 <= info["fps_measured"] <= 40
    trials = [json.loads(x) for x in (root / "trials.jsonl").read_text().splitlines()]
    assert t[0] <= trials[1]["routine_start"] + 0.2 and t[-1] >= trials[-1]["routine_start"]   # it filmed the session
    out = subprocess.run([FFPROBE or "ffprobe", "-v", "error", "-count_frames", "-show_entries",
                          "stream=codec_name,nb_read_frames", "-of", "json", str(root / info["file"])],
                         capture_output=True, text=True).stdout
    st = json.loads(out)["streams"][0]
    assert st["codec_name"] in ("h264", "mpeg4") and int(st["nb_read_frames"]) == len(rows)


@pytest.mark.skipif(not FFMPEG, reason="no ffmpeg")
def test_ffmpeg_backend_missing_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(cam, "PROVIDERS", {"fake": lambda: [{"kind": "camera", "name": "USB Cam", "index": 0,
                                                              "device": "/dev/video0"}]})
    c = cam.FFmpegCapture("/dev/video_edge_test_missing", 160, 120, 30)
    with pytest.raises(cam.CameraError, match="can't find.*USB Cam"):
        c.open()


# ============================================================================ validation
def _issues(d, tmp_path):
    return [i for i in Experiment.from_dict(d, base_dir=tmp_path).validate() if i.where == "devices.face"]


def test_validation(tmp_path):
    assert [i.level for i in _issues(doc(), tmp_path) if i.level != "warning"] == []
    no_consent = _issues(doc(consent=False), tmp_path)
    info = [i for i in no_consent if i.level == "info"]
    assert len(info) == 1 and "no consent screen" in info[0].message and "personal data" in info[0].hint
    bad = _issues(doc({"fps": 500, "device": "ftp://cam/x", "codec": "divx", "screens": ["nope"]}), tmp_path)
    msgs = {i.level + ": " + i.message for i in bad}
    assert any(m.startswith("error: fps") for m in msgs) and any("isn't one EDGE can read" in m for m in msgs)
    assert any(m.startswith("error: codec") for m in msgs) and any("no such screen" in m for m in msgs)
    # consent through the survey library counts
    d = doc(consent=False)
    d["routines"]["intro"] = {"components": [{"id": "form", "type": "survey", "end_routine": True,
                                              "questions": [{"instrument": "consent"}]}]}
    d["flow"].insert(0, "intro")
    assert not [i for i in _issues(d, tmp_path) if i.level == "info"]


def test_recording_plan_lists_the_video_and_says_it_is_personal_data(tmp_path):
    from edge.measures import recording_plan
    plan = recording_plan(Experiment.from_dict(doc({"screens": ["trial"]}), base_dir=tmp_path))
    dev = next(d for d in plan["devices"] if d["id"] == "face")
    assert dev["streams"][0]["name"] == "camera" and dev["streams"][0]["kind"] == "Video"
    assert "video/face.mp4 (or .avi)" in dev["files"] and "streams/face.camera.csv" in dev["files"]
    assert "personal data" in dev["note"]
    assert plan["video"] == [{"device": "face", "type": "camera", "note": cam.PRIVACY_NOTE, "screens": ["trial"]}]


# ============================================================================ the device test
def test_test_device_with_the_simulator_saves_a_snapshot(tmp_path):
    from edge.devtest import test_experiment_device
    exp = Experiment.from_dict(doc(), base_dir=tmp_path)
    r = test_experiment_device(exp, "face", seconds=0.6, simulate=True)
    assert r["connected"] and r["simulated"] == "sim_camera"
    assert r["camera"]["width"] == 320 and r["camera"]["fps_requested"] == 30 and r["camera"]["fps_measured"] > 20
    png = base64.b64decode(r["snapshot_png"])
    assert png.startswith(b"\x89PNG") and Path(r["snapshot"]).read_bytes() == png
    assert Path(r["snapshot"]).parent == tmp_path / "data" / "device_tests"
    assert any(m.startswith("camera: 320×240") for m in r["messages"]) and not r["marker"]


def test_cli_test_device(tmp_path, capsys):
    from edge.cli import main
    p = tmp_path / "cam.yaml"
    p.write_text(json.dumps(doc()))
    assert main(["test-device", str(p), "face", "--simulate", "--seconds", "0.5"]) == 0
    out = capsys.readouterr().out
    assert "camera: 320×240" in out and "snapshot is saved" in out


# ============================================================================ plug and play
V4L2_NAMES = {"video0": ("Integrated Camera", "0"), "video1": ("Integrated Camera", "1"), "video2": ("C922 Pro", "0")}


def test_listing_cameras_without_opening_them(tmp_path):
    sysfs = tmp_path / "video4linux"
    for node, (name, index) in V4L2_NAMES.items():
        (sysfs / node).mkdir(parents=True)
        (sysfs / node / "name").write_text(name + "\n")
        (sysfs / node / "index").write_text(index + "\n")
    got = cam.list_v4l2(sysfs)
    assert [(c["name"], c["device"]) for c in got] == [("Integrated Camera", "/dev/video0"), ("C922 Pro", "/dev/video2")]
    mac = ("[AVFoundation indev @ 0x1] AVFoundation video devices:\n[AVFoundation indev @ 0x1] [0] FaceTime HD Camera\n"
           "[AVFoundation indev @ 0x1] [1] Capture screen 0\n[AVFoundation indev @ 0x1] AVFoundation audio devices:\n"
           "[AVFoundation indev @ 0x1] [0] MacBook Pro Microphone\n")
    assert [(c["name"], c["device"]) for c in cam.parse_avfoundation(mac)] == [("FaceTime HD Camera", "0")]
    win_new = '[dshow @ 0x1] "Integrated Webcam" (video)\n[dshow @ 0x1]   Alternative name "@device_pnp_x"\n' \
              '[dshow @ 0x1] "Microphone (Realtek)" (audio)\n'
    win_old = '[dshow @ 0x1] DirectShow video devices\n[dshow @ 0x1]  "USB Video Device"\n' \
              '[dshow @ 0x1] DirectShow audio devices\n[dshow @ 0x1]  "Mic"\n'
    assert [c["name"] for c in cam.parse_dshow(win_new)] == ["Integrated Webcam"]
    assert [c["name"] for c in cam.parse_dshow(win_old)] == ["USB Video Device"]


def test_a_new_camera_offers_add_as_camera(tmp_path, monkeypatch):
    cams = []
    monkeypatch.setattr(cam, "PROVIDERS", {"fake": lambda: list(cams)})
    monkeypatch.setattr(hotplug, "SLOW", {})          # look at every poll
    w = hotplug.Watcher(kinds=("camera",))
    assert w.poll() == []                                   # the first look only sets what is there
    cams.append({"kind": "camera", "name": "Logitech C920", "index": 2, "device": "/dev/video2", "source": "v4l2"})
    ev = w.poll()
    assert len(ev) == 1 and ev[0]["event"] == "connected"
    item = ev[0]["item"]
    assert item["id"] == "camera:Logitech C920:/dev/video2" and item["label"] == "Camera “Logitech C920”"
    offer = item["identified"]["offers"][0]
    assert offer["label"] == "Camera (video)" and offer["device"] == {"type": "camera", "id": "camera",
                                                                      "options": {"device": "/dev/video2"}}
    d = doc()
    d["devices"] = []
    added = hardware_db.apply_offer(d, offer)
    assert added == {"device": "camera"} and d["devices"][0]["options"] == {"device": "/dev/video2"}
    assert not [i for i in Experiment.from_dict(d, base_dir=tmp_path).validate() if i.level == "error"]
    # is the experiment's camera there?
    pres = hotplug.presence([{"id": "camera", "type": "camera", "options": {"device": "/dev/video2"}},
                             {"id": "ip", "type": "camera", "options": {"device": "rtsp://10.0.0.9/s"}},
                             {"id": "other", "type": "camera", "options": {"device": "Brio"}},
                             {"id": "sim", "type": "sim_camera"}], list(w.current.values()))
    assert pres["camera"]["state"] == "connected" and pres["ip"]["state"] == "unknown"
    assert pres["other"]["state"] == "missing" and pres["sim"]["state"] == "unknown"
    cams.clear()
    assert w.poll()[0]["event"] == "disconnected"


def test_fake_hardware_file_and_watcher_never_opens_cameras(tmp_path, monkeypatch):
    f = tmp_path / "hw.json"
    f.write_text(json.dumps([{"kind": "camera", "name": "Brio 4K", "index": 0, "device": "0"}]))
    monkeypatch.setenv(hotplug.FAKE_ENV, str(f))
    (it,) = hotplug.scan()
    assert it["kind"] == "camera" and it["identified"]["offers"][0]["key"] == "camera"
    assert "camera" in hotplug.WATCHED and hotplug.BACKENDS["camera"] is hotplug.list_cameras
    monkeypatch.delenv(hotplug.FAKE_ENV)
    opened = []
    monkeypatch.setattr(cam, "probe_opencv", lambda *a, **k: opened.append(1) or [])
    hotplug.Watcher(kinds=("camera",)).poll()
    assert opened == []                                     # the watcher only lists


# ============================================================================ Try it: the browser's camera, behind the guard
@pytest.fixture
def server(tmp_path):
    from edge.builder.server import BuilderApp, make_handler
    app = BuilderApp(tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path, app
    httpd.shutdown()


def _req(url, body=None, ctype="application/json", headers=None):
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": ctype, **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return json.loads(raw) if r.headers.get_content_type() == "application/json" else raw
    except urllib.error.HTTPError as e:
        return {"status": e.code, **json.loads(e.read() or b"{}")}


def _wait(fn, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.03)
    raise AssertionError("timed out")


WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 200


def test_try_it_uploads_the_browsers_camera_recording(server):
    from edge import features
    url, root, app = server
    d = doc()
    d["routines"]["trial"]["components"][0]["duration"] = 1.0
    assert _req(url + "/api/play/start", {"experiment": d})["ok"]
    f = _wait(lambda: (_req(url + "/api/play/frame").get("video") or None))
    assert f == ["face"]          # the camera asks to be filmed; the browser only does it if the person allows it
    up = "/api/play/video?device="
    assert _req(url + up + "face", WEBM, "video/webm", {"Origin": "http://evil.example"})["status"] == 403
    assert _req(url + up + "../../evil", WEBM, "video/webm")["ok"] is False
    assert _req(url + up + "face", b"<html>not a video</html>", "video/webm")["ok"] is False
    assert _req(url + "/api/play/video", WEBM, "video/webm")["status"] == 400            # ?device= is needed
    r = _req(url + up + "face", WEBM, "video/webm")
    assert r == {"ok": True, "saved": "face.webm"}
    saved = list((root / "data" / "dry_runs" / "try").rglob("video/face.webm"))
    assert len(saved) == 1 and saved[0].read_bytes() == WEBM
    meta = json.loads(saved[0].with_name("face.tryit.json").read_text())
    assert meta["source"] == "browser (Try it)" and "approximate" in meta["note"]
    _req(url + "/api/play/stop", {})
    # turned off: refused
    features.set_feature("cameras", False)
    r = _req(url + up + "face", WEBM, "video/webm")
    assert r["status"] == 403 and r["feature"] == "cameras"


def test_run_page_camera_preview_endpoint(server):
    from edge import features
    url, root, app = server
    png = cam.png_rgb(4, 3, bytes(36))
    app.runs["123"] = {"camera_png": {"face": png}}
    assert _req(url + "/api/run_camera?id=123&device=face") == png
    assert _req(url + "/api/run_camera?id=123&device=other")["status"] == 404
    features.set_feature("cameras", False)
    assert _req(url + "/api/run_camera?id=123&device=face")["status"] == 403


def test_the_monitor_sends_a_small_preview(tmp_path, monkeypatch, capsys):
    from edge.monitor import PREFIX
    monkeypatch.setenv("EDGE_MONITOR", "1")
    monkeypatch.setenv("EDGE_HARDWARE_INTERVAL", "0")
    run_headless(doc(), tmp_path, simulate=True)
    evs = [json.loads(line[len(PREFIX):]) for line in capsys.readouterr().out.splitlines() if line.startswith(PREFIX)]
    prev = [e for e in evs if e["type"] == "camera"]
    assert prev and prev[0]["device"] == "face" and prev[0]["w"] <= 160
    assert base64.b64decode(prev[0]["png"]).startswith(b"\x89PNG")


# ============================================================================ privacy: support bundles never include video
def test_support_bundle_never_includes_video(tmp_path):
    from edge.support import is_video, make_bundle
    _, session, _ = run_headless(doc(), tmp_path, simulate=True)
    root = Path(session.data.root)
    res = make_bundle(root, tmp_path / "bundle.zip", include_data=True)
    with zipfile.ZipFile(res["bundle"]) as z:
        names = z.namelist()
        readme = z.read("README.txt").decode()
    assert not [n for n in names if n.endswith((".mp4", ".avi", ".webm")) or "video/" in n]
    assert "Video recordings (cameras) are never included" in readme
    assert is_video("session/video/face.frames.csv") and is_video("x/face.mp4") and not is_video("session/frames.csv")
