"""Cameras: ``camera`` (a webcam, a USB capture device or a network camera) and ``sim_camera`` (its simulator).

A camera films the participant (face, hands, behaviour) or a scene, in sync with the experiment::

    devices:
      - id: face
        type: camera
        options:
          device: 0                 # camera number, its name, /dev/video2, or rtsp://user:pass@192.168.1.20/stream1
          width: 1280
          height: 720
          fps: 30
          codec: auto               # auto = H.264 in MP4 where available, else MJPEG in AVI
          screens: [trial]          # only while these screens show (empty: the whole session)
          mirror: false
          preview: true             # a small picture on the Run page every 2 s
          marker_overlay: false     # the marker's label in a corner of the video, and a white square

What it writes into the session folder: ``video/<id>.mp4`` (or .avi), ``video/<id>.frames.csv`` (every frame with
its time on EDGE's master clock), ``video/<id>.markers.csv`` (every event marker and the frame it falls on) and the
stream ``streams/<id>.camera.csv``. session.json says how many frames were recorded and dropped and the measured
frame rate; the session report has a Cameras section. Capture runs in its own thread (and with FFmpeg in its own
process) and the video is encoded in another, so the experiment's frame loop never waits for the camera.

In a Test run (and ``--simulate-devices``) ``sim_camera`` stands in: synthetic pictures (a moving bar and square)
with the frame time burned in, on the session's clock, so everything works without a camera. In Try it nothing is
filmed unless the person turns on "Use my camera": then the browser records with its own camera and the file is
saved as ``video/<id>.webm``.
"""

from __future__ import annotations

import base64
import threading
from pathlib import Path
from typing import Any

from .. import camera as cam
from ..events import Marker
from . import register
from .base import Device, DeviceError


def _screens(v: Any) -> list[str]:
    if v in (None, "", []):
        return []
    if isinstance(v, str):
        return [s.strip() for s in v.split(",") if s.strip()]
    if isinstance(v, (list, tuple)):
        return [str(s) for s in v if str(s).strip()]
    return []


def _has_consent(exp: Any) -> bool:
    """A consent screen: a screen or item named …consent…, or a survey asking the consent questionnaire."""
    for rid, r in (exp.routines or {}).items():
        if "consent" in str(rid).lower():
            return True
        for c in r.components:
            if "consent" in str(c.id).lower():
                return True
            p = c.props or {}
            if c.type == "html" and "consent" in str(p.get("file") or "").lower():
                return True
            if c.type == "survey":
                for q in p.get("questions") or []:
                    if isinstance(q, dict) and str(q.get("instrument") or "").lower() == "consent":
                        return True
    return False


@register
class Camera(Device):
    type_name = "camera"
    feature = "cameras"
    description = ("Video camera filmed in sync. A webcam, USB or network camera: video/<id>.mp4 with every frame's "
                   "time on EDGE's clock.")
    capabilities = {"stream", "markers", "video"}
    options_schema = {
        "device": {"type": "str", "default": "0",
                   "help": "camera number (0 = the first), its name, or a network camera's rtsp:// or http:// address"},
        "width": {"type": "int", "default": 640, "help": "picture width (pixels)"},
        "height": {"type": "int", "default": 480, "help": "picture height (pixels)"},
        "fps": {"type": "float", "default": 30.0, "help": "frames per second to ask the camera for"},
        "codec": {"type": "choice", "choices": list(cam.CODECS), "default": "auto",
                  "help": "auto: H.264 in MP4 where available, else MJPEG in AVI"},
        "screens": {"type": "list", "default": [],
                    "help": "record only while these screens show (empty: the whole session)"},
        "mirror": {"type": "bool", "default": False, "help": "flip the picture left to right, like a mirror"},
        "preview": {"type": "bool", "default": True, "help": "show a small picture on the Run page every 2 s"},
        "marker_overlay": {"type": "bool", "default": False,
                           "help": "write each marker's label in a corner of the video, with a white square on its "
                                   "first frame, to check the sync by eye"},
        "backend": {"type": "choice", "choices": list(cam.BACKENDS), "default": "auto",
                    "help": "how to read the camera: OpenCV or the FFmpeg program (auto: OpenCV when installed)"},
        "latency": {"type": "float", "default": 0.0,
                    "help": "the camera's delay from picture to computer, subtracted from frame times (s)"},
        "connect_timeout": {"type": "float", "default": 10.0, "help": "seconds to wait for the first picture"},
    }
    SIMULATED = False

    # ---------------------------------------------------------------- what it records (known before it runs)
    @classmethod
    def planned_streams(cls, options: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        o = cls.resolve_options(options or {})
        scr = _screens(o.get("screens"))
        return [{"name": "camera", "kind": "Video", "channels": ["frame", "camera_time"],
                 "srate": None if scr else float(o.get("fps") or 30),
                 "what": f"one row per video frame ({float(o.get('fps') or 30):g} frames/s"
                         + (f", only during {', '.join(scr)})" if scr else ")")
                         + " with its time on the master clock; the video itself is in video/"}]

    @classmethod
    def planned_files(cls, did: str, options: dict[str, Any] | None = None) -> list[str]:
        return [f"video/{did}.mp4 (or .avi)", f"video/{did}.frames.csv", f"video/{did}.markers.csv"]

    @classmethod
    def records_note(cls, options: dict[str, Any] | None = None) -> str:
        return "films the participant: " + cam.PRIVACY_NOTE

    @classmethod
    def available(cls) -> tuple[bool, str]:
        return cam.capture_available()

    @classmethod
    def validate_options(cls, spec: Any, exp: Any) -> list:
        from ..model import Issue
        where = f"devices.{spec.id}"
        o = cls.resolve_options(spec.options)
        out: list = []
        dev = o.get("device")
        if isinstance(dev, str) and "://" in dev and not dev.lower().startswith(cam.URL_SCHEMES):
            out.append(Issue("error", where, f"the camera address '{cam.redact_url(dev)}' isn't one EDGE can read",
                             hint="network cameras: rtsp://… or http://… (see the camera's manual for its stream address)"))
        for k, lo, hi in (("width", 16, 7680), ("height", 16, 4320)):
            v = o.get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                out.append(Issue("error", where, f"{k} must be a number of pixels between {lo} and {hi}", hint="e.g. 1280 × 720"))
        f = o.get("fps")
        if not isinstance(f, (int, float)) or isinstance(f, bool) or not 1 <= f <= 240:
            out.append(Issue("error", where, "fps must be between 1 and 240 frames per second", hint="most webcams: 30"))
        if o.get("codec") not in cam.CODECS:
            out.append(Issue("error", where, f"codec must be one of {', '.join(cam.CODECS)}"))
        if o.get("backend") not in cam.BACKENDS:
            out.append(Issue("error", where, f"backend must be one of {', '.join(cam.BACKENDS)}"))
        raw = o.get("screens")
        if raw not in (None, "", []) and not isinstance(raw, (list, str)):
            out.append(Issue("error", where, "screens must be a list of screen names"))
        unknown = [s for s in _screens(raw) if s not in (exp.routines or {})]
        if unknown:
            out.append(Issue("warning", where, f"the camera records during {', '.join(unknown)}, but there is no such screen",
                             hint=f"screens: {', '.join(list(exp.routines)[:8])}"))
        if not cls.SIMULATED:
            ok, why = cam.capture_available()
            if not ok:
                out.append(Issue("warning", where, f"this computer can't read cameras yet ({why})",
                                 hint="Test runs still work: they use a simulated camera"))
        if getattr(spec, "record", True) and not _has_consent(exp):
            out.append(Issue("info", where, "the camera films participants, but the experiment has no consent screen",
                             hint="video is personal data: add a consent screen before the task (Surveys › Informed "
                                  "consent) and keep the videos like other identifiable data"))
        return out

    # ---------------------------------------------------------------- lifecycle
    def _init_state(self) -> None:
        o = self.options
        self.req_w, self.req_h, self.req_fps = int(o["width"]), int(o["height"]), float(o["fps"])
        self.width, self.height, self.actual_fps = self.req_w, self.req_h, self.req_fps
        self.screens = _screens(o.get("screens"))
        self.backend_name = ""
        self._lock = threading.Lock()
        self.frames_seen = 0          # every picture since connect
        self.frames_live = 0          # pictures while recording (start() .. stop())
        self.missed = 0               # pictures the camera didn't deliver (gaps in the frame times)
        self._t_first: float | None = None
        self._t_last: float | None = None
        self._prev_t: float | None = None
        self._prev_seg = -1
        self._seg = 0
        self._gate = not self.screens
        self._screen: str | None = None
        self.last_frame: tuple[bytes | None, int, int, float, int] | None = None
        self.recorder: cam.Recorder | None = None
        self.rec_stats: dict[str, Any] = {}
        self.browser = False
        self.capture: cam.Capture | None = None

    def connect(self) -> None:
        self._init_state()
        o = self.options
        from .. import features
        if not features.enabled("cameras"):       # a lab that doesn't film participants turns cameras off
            raise DeviceError(features.cli_message("cameras"))
        try:
            self.capture = cam.make_capture(o.get("device"), self.req_w, self.req_h, self.req_fps,
                                            str(o.get("backend") or "auto"))
        except cam.CameraError as e:
            raise DeviceError(str(e)) from e
        self.backend_name = self.capture.name
        self._ready = threading.Event()
        self._fail: Exception | None = None
        self.spawn(self._capture_loop, name=f"{self.id}-camera")
        timeout = float(o.get("connect_timeout") or 10.0)
        if not self._ready.wait(timeout):
            self._stop.set()
            self._close_capture()
            raise DeviceError(f"{cam.describe_device(o.get('device'))} sent no picture within {timeout:g} s: "
                              + (cam.missing_message(o.get("device")) if cam.parse_device(o.get("device"))[0] == "url"
                                 else "is it busy in another program, or still starting?"))
        if self._fail is not None:
            self._stop.set()
            self._close_capture()
            raise DeviceError(str(self._fail))
        self._declare()

    def _declare(self) -> None:
        self.add_stream("camera", ["frame", "camera_time"], 0.0 if self.screens else self.actual_fps, "Video",
                        units=["", "s"], time_base="master")
        self.connected = True

    def _capture_loop(self) -> None:
        capture = self.capture
        assert capture is not None
        try:
            capture.open()
        except cam.CameraError as e:
            self._fail = e
            self._ready.set()
            return
        except Exception as e:      # an unexpected backend failure: say what it was
            self._fail = cam.CameraError(f"{cam.describe_device(self.options.get('device'))} could not be opened: "
                                         f"{type(e).__name__}: {e}")
            self._ready.set()
            return
        self.width, self.height = capture.width, capture.height
        if capture.fps and 0 < capture.fps < 1000:
            self.actual_fps = capture.fps
        latency = float(self.options.get("latency") or 0.0)
        n = 0
        while not self.should_stop:
            try:
                got = capture.read()
            except Exception as e:
                got = None
                self.errors.append(f"reading the camera failed: {type(e).__name__}: {e}")
            if got is None:
                if not self.should_stop:
                    if not self._ready.is_set():
                        self._fail = cam.CameraError(cam.missing_message(self.options.get("device")))
                    else:
                        self.errors.append(f"{cam.describe_device(self.options.get('device'))} stopped sending "
                                           f"pictures after {n} frames (unplugged, or taken by another program)")
                break
            data, cam_t = got
            t = self.clock() - latency
            self._ready.set()
            self._on_frame(data, cam_t, t, n, capture.width, capture.height)
            n += 1
        self._ready.set()

    def _on_frame(self, data: bytes | None, cam_t: float | None, t: float, n: int, w: int, h: int) -> None:
        with self._lock:
            self.frames_seen += 1
            self.last_frame = (data, w, h, t, n)
            if not self.recording:
                return
            if self._t_first is None:
                self._t_first = t
            self._t_last = t
            self.frames_live += 1
            gate = self._gate
            if gate:
                if self._prev_t is not None and self._prev_seg == self._seg:
                    period = 1.0 / (self.actual_fps or self.req_fps)
                    iv = t - self._prev_t
                    if iv > 1.5 * period:
                        self.missed += max(0, int(round(iv / period)) - 1)
                self._prev_t, self._prev_seg = t, self._seg
            screen = self._screen
            rec = self.recorder
        if gate and rec is not None:
            rec.put(cam.Frame(n, t, cam_t, data, w, h, screen))

    def start(self) -> None:
        sess = self.session
        root = getattr(getattr(sess, "data", None), "root", None)
        recording = root is not None and (self.id, "camera") in getattr(sess.data, "streams", {})
        if recording and getattr(getattr(sess, "backend", None), "name", "") == "browser" and self.SIMULATED:
            # Try it: the browser films with its own camera when the person allows it (nothing is made up here)
            self.browser = True
            start_video = getattr(sess.backend, "start_video", None)
            if start_video is not None:
                start_video(self.id, Path(root) / cam.VIDEO_DIR / f"{self.id}.webm")
        elif recording:
            mon = getattr(sess, "monitor", None)
            preview = None
            if self.options.get("preview") and mon is not None:
                def preview(w: int, h: int, rgb: bytes, _did: str = self.id) -> None:
                    mon.emit({"type": "camera", "device": _did, "w": w, "h": h, **self._live_numbers(),
                              "png": base64.b64encode(cam.png_rgb(w, h, rgb, 6)).decode("ascii")})
            self.recorder = cam.Recorder(Path(root) / cam.VIDEO_DIR, self.id, self.actual_fps,
                                         str(self.options.get("codec") or "auto"), bool(self.options.get("mirror")),
                                         bool(self.options.get("marker_overlay")),
                                         on_frame=lambda t, v: self.emit("camera", t, v, arrival=t, sync=False),
                                         preview=preview, max_queue=0 if self.SIMULATED else max(8, int(self.actual_fps * 2)),
                                         synthetic=self.SIMULATED)
        with self._lock:
            self.recording = True

    def poll(self) -> None:
        sess = self.session
        scr = getattr(sess, "current_screen", None) if sess is not None else None
        with self._lock:
            self._screen = scr
            if self.screens:
                gate = scr in self.screens
                if gate and not self._gate:
                    self._seg += 1
                self._gate = gate

    def send_marker(self, marker: Marker) -> None:
        if self.recorder is not None:
            self.recorder.marker(marker.time, marker.label, marker.code)

    def stop(self) -> None:
        with self._lock:
            self.recording = False
        if self.browser:
            stop_video = getattr(getattr(self.session, "backend", None), "stop_video", None)
            if stop_video is not None:
                stop_video(self.id)
        rec, self.recorder = self.recorder, None
        if rec is not None:
            self.rec_stats = rec.close()
            if self.rec_stats.get("error"):
                self.errors.append(f"writing the video failed: {self.rec_stats['error']}")
            if rec.queue_drops:
                self.errors.append(f"{rec.queue_drops} frame(s) were dropped because the video encoder couldn't keep "
                                   "up: choose a smaller picture size or frame rate")

    def _close_capture(self) -> None:
        c = self.capture
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def close(self) -> None:
        self._stop.set()
        self._close_capture()
        super().close()

    # ---------------------------------------------------------------- what happened
    def _live_numbers(self) -> dict[str, Any]:
        dur = (self._t_last - self._t_first) if self._t_first is not None and self._t_last is not None else 0.0
        fps = round((self.frames_live - 1) / dur, 2) if dur > 0 and self.frames_live > 1 else None
        rec = self.recorder
        written = rec.written if rec is not None else self.rec_stats.get("frames", 0)
        qd = rec.queue_drops if rec is not None else self.rec_stats.get("queue_drops", 0)
        return {"fps_measured": fps, "frames": written, "dropped": self.missed + qd}

    def snapshot(self) -> tuple[int, int, bytes] | None:
        """The latest picture (width, height, RGB)."""
        lf = self.last_frame
        if lf is None:
            return None
        data, w, h, t, n = lf
        if data is None:
            buf = cam.synthetic_frame(w, h, t)
            cam.burn_time(buf, w, h, t, n)
            data = bytes(buf)
        if self.options.get("mirror"):
            data = cam.mirror_rgb(data, w, h)
        return w, h, data

    def snapshot_png(self) -> bytes | None:
        s = self.snapshot()
        return cam.png_rgb(s[0], s[1], s[2], 6) if s else None

    def info(self) -> dict[str, Any]:
        dev = self.options.get("device")
        out: dict[str, Any] = {"video": True, "device": cam.redact_url(str(dev)) if isinstance(dev, str) else dev,
                               "backend": self.backend_name or ("simulated" if self.SIMULATED else ""),
                               "width": self.width, "height": self.height, "fps_requested": self.req_fps,
                               "fps_camera": round(self.actual_fps, 3)}
        if self.SIMULATED:
            out["simulated"] = True
        if self.screens:
            out["screens"] = list(self.screens)
        if self.frames_live or self.rec_stats or self.recorder is not None:
            live = self._live_numbers()
            out.update(live)
            recorded = int(live["frames"] or 0)
            expected = recorded + int(live["dropped"] or 0)
            out["dropped_pct"] = round(100.0 * int(live["dropped"] or 0) / expected, 2) if expected else 0.0
            for k in ("file", "file_bytes", "codec"):
                if self.rec_stats.get(k) is not None:
                    out[k] = self.rec_stats[k]
            if self.options.get("mirror"):
                out["mirror"] = True
            if self.options.get("marker_overlay"):
                out["marker_overlay"] = True
        if self.browser:
            out["browser"] = True
        return out


@register
class SimCamera(Camera):
    type_name = "sim_camera"
    description = "Simulated camera for Test runs (synthetic pictures with the frame time burned in)."
    in_compact_primer = False     # swapped in automatically: the small assistant primer doesn't need it
    capabilities = {"stream", "markers", "video"}
    SIMULATED = True
    MAX_SIZE = (320, 240)        # synthetic pictures stay small, so Test runs stay quick

    @classmethod
    def available(cls) -> tuple[bool, str]:
        return True, ""

    def connect(self) -> None:
        self._init_state()
        self.width, self.height = min(self.req_w, self.MAX_SIZE[0]), min(self.req_h, self.MAX_SIZE[1])
        self.backend_name = "simulated"
        self._k = 0
        self._t0: float | None = None
        t = self.clock()
        self.last_frame = (None, self.width, self.height, t, 0)
        self._declare()

    def start(self) -> None:
        super().start()
        self._t0 = self.clock()
        self._k = 0

    def poll(self) -> None:
        super().poll()
        if not self.recording or self._t0 is None or self.browser:
            return
        now = self.clock()
        fps = self.actual_fps
        while True:
            t = self._t0 + self._k / fps
            if t > now:
                break
            self._on_frame(None, self._k / fps, t, self._k, self.width, self.height)
            self._k += 1

    def close(self) -> None:
        self._stop.set()
        self.connected = False
