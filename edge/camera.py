"""Cameras: capture, timestamping, video files and the tables that tie the video to the experiment.

The ``camera`` device (:mod:`edge.devices.camera`) films the participant (face, hands, behaviour) or a scene while
the experiment runs. This module holds everything that is not the device itself:

* **capture backends** (:class:`OpenCVCapture`, :class:`FFmpegCapture`), each optional: OpenCV
  (``pip install edge-experiments[camera]``) or the system's FFmpeg program (dshow on Windows, avfoundation on
  macOS, v4l2 on Linux, rtsp/http for network cameras). Both deliver RGB pictures, read in their own thread
  (FFmpeg also in its own process), so the experiment's frame loop never waits for the camera;
* **video writers** (:class:`FFmpegWriter`, :class:`OpenCVWriter` and, with neither installed, the plain-Python
  :class:`PngAviWriter`: an AVI of PNG pictures, lossless but large, used by the simulated camera);
* the **recorder** (:class:`Recorder`): a thread that writes the video, ``video/<device>.frames.csv`` (every frame
  with its time on EDGE's master clock), ``video/<device>.markers.csv`` (every event marker with the frame it falls
  on), an optional marker overlay (the marker's label in a corner, and a white square on the first frame after
  it, for checking the sync by eye) and a small preview for the Run page;
* **synthetic pictures** for the simulated camera (a moving bar and square, with the frame time burned in);
* **listing cameras** for plug and play (:func:`list_cameras`: /sys/class/video4linux on Linux, FFmpeg's device
  list on macOS and Windows; nothing is opened) and the error messages that name the cameras that exist;
* the **export tables**: :func:`video_manifest` (one row per video file) and :func:`trial_frames` (which frames
  belong to which screen of which trial).

Times: a frame's ``master_time`` is when EDGE received it, minus the device's ``latency`` option. A webcam's
own exposure-to-USB delay (typically 30 to 100 ms) is not measured; see docs/DEVICES.md#cameras.
"""

from __future__ import annotations

import bisect
import csv
import importlib.util
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

INSTALL_HINT = ("install OpenCV (pip install edge-experiments[camera]) or FFmpeg (Windows: an ffmpeg.org build on "
                "PATH; macOS: brew install ffmpeg; Ubuntu/Debian: sudo apt install ffmpeg)")
VIDEO_DIR = "video"
URL_SCHEMES = ("rtsp://", "rtsps://", "http://", "https://")
CODECS = ("auto", "h264", "mjpeg")
BACKENDS = ("auto", "opencv", "ffmpeg")
PRIVACY_NOTE = ("video of participants is personal data: store it like other identifiable data, get consent for "
                "filming, and never send it in a support bundle")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CameraError(RuntimeError):
    """The camera can't be used: missing, busy, unreachable, or nothing installed to read it."""


def ffmpeg_path() -> str | None:
    """The FFmpeg program (``EDGE_FFMPEG`` overrides where it is)."""
    p = os.environ.get("EDGE_FFMPEG")
    if p:
        return p if Path(p).exists() else None
    return shutil.which("ffmpeg")


def have_opencv() -> bool:
    try:
        return importlib.util.find_spec("cv2") is not None
    except (ImportError, ValueError):
        return False


def capture_available() -> tuple[bool, str]:
    """Whether this computer can read a camera at all (OpenCV or FFmpeg)."""
    if have_opencv() or ffmpeg_path():
        return True, ""
    return False, f"neither OpenCV nor FFmpeg is installed: {INSTALL_HINT}"


_ENCODERS: dict[str, set[str]] = {}


def ffmpeg_encoders(ff: str) -> set[str]:
    if ff not in _ENCODERS:
        try:
            out = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10,
                                 creationflags=_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _ENCODERS[ff] = {m.group(1) for m in re.finditer(r"^\s*[VAS][\w.]{5}\s+(\S+)", out, re.M)}
    return _ENCODERS[ff]


# ============================================================================ pictures (RGB24, rows top to bottom)
_GLYPHS = {
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 10001 11001 10101 10011 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 10101 01010", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    ".": "00000 00000 00000 00000 00000 01100 01100", ":": "00000 01100 01100 00000 01100 01100 00000",
    "=": "00000 00000 11111 00000 11111 00000 00000", "-": "00000 00000 00000 11111 00000 00000 00000",
    "_": "00000 00000 00000 00000 00000 00000 11111", "/": "00000 00001 00010 00100 01000 10000 00000",
    "(": "00010 00100 01000 01000 01000 00100 00010", ")": "01000 00100 00010 00010 00010 00100 01000",
    "+": "00000 00100 00100 11111 00100 00100 00000", "#": "01010 01010 11111 01010 11111 01010 01010",
    ",": "00000 00000 00000 00000 01100 00100 01000", " ": "00000 00000 00000 00000 00000 00000 00000",
    "?": "01110 10001 00001 00010 00100 00000 00100",
}
GLYPHS = {k: [row for row in v.split()] for k, v in _GLYPHS.items()}


def fill_rect(buf: bytearray, w: int, h: int, x: int, y: int, rw: int, rh: int, color: tuple[int, int, int]) -> None:
    x0, y0, x1, y1 = max(0, x), max(0, y), min(w, x + rw), min(h, y + rh)
    if x1 <= x0 or y1 <= y0:
        return
    pat = bytes(color) * (x1 - x0)
    for yy in range(y0, y1):
        o = (yy * w + x0) * 3
        buf[o:o + len(pat)] = pat


def text_size(text: str, scale: int = 1) -> tuple[int, int]:
    return len(text) * 6 * scale, 7 * scale


def draw_text(buf: bytearray, w: int, h: int, x: int, y: int, text: str, color: tuple[int, int, int] = (255, 255, 255),
              scale: int = 1, background: tuple[int, int, int] | None = (0, 0, 0)) -> None:
    """Text in EDGE's 5 x 7 pixel font (capitals, digits, . : = - _ / ( ) + # ,), ``scale`` pixels per dot."""
    tw, th = text_size(text, scale)
    if background is not None:
        fill_rect(buf, w, h, x - scale, y - scale, tw + scale, th + 2 * scale, background)
    for i, ch in enumerate(text.upper()):
        rows = GLYPHS.get(ch, GLYPHS["?"])
        gx = x + i * 6 * scale
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "1":
                    fill_rect(buf, w, h, gx + rx * scale, y + ry * scale, scale, scale, color)


def mirror_rgb(data: bytes, w: int, h: int) -> bytes:
    """Flip the picture left to right (like a mirror)."""
    stride = w * 3
    rev = data[::-1]                       # rows reversed and every pixel reversed (BGR order)
    out = bytearray(len(data))
    out[0::3], out[1::3], out[2::3] = rev[2::3], rev[1::3], rev[0::3]
    return b"".join(bytes(out[(h - 1 - y) * stride:(h - y) * stride]) for y in range(h))


def downscale(data: bytes, w: int, h: int, max_w: int = 160) -> tuple[bytes, int, int]:
    """A small copy (every k-th pixel), for previews."""
    k = max(1, -(-w // max_w))
    if k == 1:
        return bytes(data), w, h
    stride = w * 3
    nw = len(range(0, w, k))
    rows = []
    for y in range(0, h, k):
        row = data[y * stride:(y + 1) * stride]
        px = bytearray(nw * 3)
        px[0::3], px[1::3], px[2::3] = row[0::3 * k], row[1::3 * k], row[2::3 * k]
        rows.append(bytes(px))
    return b"".join(rows), nw, len(rows)


def synthetic_frame(w: int, h: int, t: float) -> bytearray:
    """The simulated camera's picture at time ``t``: a bar sweeping left to right every 2 s and a square bouncing up
    and down every 3 s, so dropped or repeated frames are visible."""
    bg, bar = bytes((38, 42, 50)), bytes((240, 196, 60))
    bw = max(2, w // 16)
    x = int(((t % 2.0) / 2.0) * (w - bw))
    row = bg * x + bar * bw + bg * (w - x - bw)
    buf = bytearray(row * h)
    s = max(4, min(w, h) // 8)
    phase = (t / 1.5) % 2.0
    y = int((phase if phase < 1 else 2 - phase) * (h - s))
    fill_rect(buf, w, h, w // 2 - s // 2, y, s, s, (90, 180, 255))
    return buf


def burn_time(buf: bytearray, w: int, h: int, t: float, index: int) -> None:
    scale = max(1, w // 320)
    label = f"T={t:.3f} F={index}"
    draw_text(buf, w, h, 3 * scale, h - 10 * scale, label, scale=scale)


def png_rgb(w: int, h: int, rgb: bytes, level: int = 1) -> bytes:
    """A PNG file of an RGB picture, with nothing but the standard library."""
    stride = w * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b""))


# ============================================================================ which camera
def parse_device(device: Any) -> tuple[str, Any]:
    """('index', 0) | ('path', '/dev/video2') | ('url', 'rtsp://…') | ('lavfi', 'testsrc') | ('name', 'Logitech C920')."""
    if device is None or (isinstance(device, str) and not device.strip()):
        return "index", 0
    if isinstance(device, bool):
        return "index", 0
    if isinstance(device, (int, float)):
        return "index", int(device)
    s = str(device).strip()
    if s.isdigit():
        return "index", int(s)
    if s.lower().startswith(URL_SCHEMES):
        return "url", s
    if s.startswith("/dev/"):
        return "path", s
    if s.lower().startswith("lavfi:"):
        return "lavfi", s[6:] or "testsrc"
    return "name", s


def describe_device(device: Any) -> str:
    kind, v = parse_device(device)
    if kind == "index":
        return f"camera {v}" + (" (the first one)" if v == 0 else "")
    if kind == "url":
        return f"the network camera at {redact_url(v)}"
    if kind == "lavfi":
        return f"FFmpeg's test picture ({v})"
    return f"the camera “{v}”"


def redact_url(url: str) -> str:
    """rtsp://user:secret@host/… → rtsp://user:•••@host/… (passwords never go into logs or session.json)."""
    return re.sub(r"(://[^/:@]+):[^@/]*@", r"\1:•••@", url)


# ============================================================================ listing cameras (passive: nothing is opened)
def list_v4l2(sysfs: Path = Path("/sys/class/video4linux")) -> list[dict[str, Any]]:
    """Linux: the capture nodes the kernel knows (a webcam has a second, metadata node: index 1, left out)."""
    out: list[dict[str, Any]] = []
    if not sysfs.is_dir():
        return out

    def num(p: Path) -> int:
        m = re.search(r"(\d+)$", p.name)
        return int(m.group(1)) if m else 0
    for d in sorted(sysfs.glob("video*"), key=num):
        try:
            if (d / "index").exists() and (d / "index").read_text().strip() not in ("", "0"):
                continue
            name = (d / "name").read_text().strip() if (d / "name").exists() else d.name
        except OSError:
            continue
        it: dict[str, Any] = {"kind": "camera", "name": name, "index": num(d), "device": f"/dev/{d.name}",
                              "source": "v4l2"}
        try:
            p = (d / "device").resolve()
            for _ in range(4):
                if (p / "idVendor").exists():
                    it["vid"] = (p / "idVendor").read_text().strip().lower()
                    it["pid"] = (p / "idProduct").read_text().strip().lower()
                    break
                p = p.parent
        except OSError:
            pass
        out.append(it)
    return out


def parse_avfoundation(text: str) -> list[dict[str, Any]]:
    """``ffmpeg -f avfoundation -list_devices true -i ""`` (macOS): the video devices, by number."""
    out, inside = [], False
    for line in text.splitlines():
        if "AVFoundation video devices" in line:
            inside = True
            continue
        if "AVFoundation audio devices" in line:
            break
        m = re.search(r"\]\s*\[(\d+)\]\s*(.+?)\s*$", line)
        if inside and m:
            name = m.group(2)
            if name.lower().startswith("capture screen"):
                continue          # the screen, not a camera
            out.append({"kind": "camera", "name": name, "index": int(m.group(1)), "device": m.group(1),
                        "source": "avfoundation"})
    return out


def parse_dshow(text: str) -> list[dict[str, Any]]:
    """``ffmpeg -f dshow -list_devices true -i dummy`` (Windows): the video devices, by name."""
    out: list[dict[str, Any]] = []
    section = None
    for line in text.splitlines():
        if "DirectShow video devices" in line:
            section = "video"
            continue
        if "DirectShow audio devices" in line:
            section = "audio"
            continue
        if "Alternative name" in line:
            continue
        m = re.search(r'"([^"]+)"\s*(\((video|audio|none)[^)]*\))?', line)
        if not m:
            continue
        kind = m.group(3) or section
        if kind == "video":
            out.append({"kind": "camera", "name": m.group(1), "index": len(out), "device": m.group(1),
                        "source": "dshow"})
    return out


def list_ffmpeg_devices(ff: str | None = None, platform: str | None = None, timeout: float = 6.0) -> list[dict[str, Any]]:
    """macOS / Windows: FFmpeg's list of the cameras (it lists them; no picture is taken)."""
    ff = ff or ffmpeg_path()
    platform = platform or sys.platform
    if not ff:
        return []
    if platform == "darwin":
        cmd, parse = [ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""], parse_avfoundation
    elif platform.startswith("win"):
        cmd, parse = [ff, "-hide_banner", "-f", "dshow", "-list_devices", "true", "-i", "dummy"], parse_dshow
    else:
        return []
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse((r.stderr or "") + (r.stdout or ""))


def probe_opencv(max_index: int = 4) -> list[dict[str, Any]]:  # pragma: no cover - needs OpenCV and a camera
    """Open camera numbers 0 … max_index-1 with OpenCV to see which exist. This OPENS them (the camera light may
    blink), so it is only used by an explicit scan when nothing else could list the cameras."""
    if not have_opencv():
        return []
    import cv2
    out = []
    for i in range(max_index):
        cap = cv2.VideoCapture(i, _cv_api(cv2))
        try:
            if cap.isOpened():
                out.append({"kind": "camera", "name": f"Camera {i}", "index": i, "device": str(i), "source": "opencv"})
        finally:
            cap.release()
    return out


# where cameras are looked for; tests replace these with fake providers
PROVIDERS: dict[str, Callable[[], list[dict[str, Any]]]] = {
    "v4l2": lambda: list_v4l2() if sys.platform.startswith("linux") else [],
    "ffmpeg": lambda: list_ffmpeg_devices() if sys.platform == "darwin" or sys.platform.startswith("win") else [],
}


def list_cameras(probe: bool = False) -> list[dict[str, Any]]:
    """The cameras connected to this computer, without opening any of them (``probe=True``: if none could be
    listed, try opening the first few numbers with OpenCV)."""
    out: list[dict[str, Any]] = []
    for fn in list(PROVIDERS.values()):
        try:
            out += [dict(x) for x in fn() or []]
        except Exception:
            continue
    if probe and not out:
        try:
            out = probe_opencv()
        except Exception:
            out = []
    return out


def cameras_text(cams: list[dict[str, Any]] | None = None) -> str:
    cams = list_cameras() if cams is None else cams
    if not cams:
        return "EDGE found no cameras on this computer"
    return "Cameras on this computer: " + "; ".join(
        f"{c.get('device')} ({c.get('name')})" if str(c.get("device")) != str(c.get("name")) else f"“{c.get('name')}”"
        for c in cams)


def missing_message(device: Any, cams: list[dict[str, Any]] | None = None) -> str:
    kind, _ = parse_device(device)
    if kind == "url":
        return (f"{describe_device(device)} doesn't answer: check the address, the user name and password, that the "
                "camera is on and on the same network, and that its RTSP/HTTP stream is turned on")
    return f"EDGE can't find {describe_device(device)} on this computer. {cameras_text(cams)}. Is it plugged in?"


def busy_message(device: Any) -> str:
    return (f"{describe_device(device)} is busy: another program is using it (a video call, the browser, the "
            "camera app, another EDGE session). Close that program and try again")


def classify_error(text: str) -> str:
    """'busy', 'missing', 'network', 'denied' or '' from a backend's error output."""
    t = text.lower()
    if "busy" in t or "in use" in t or "ebusy" in t or "could not lock" in t:
        return "busy"
    if "permission denied" in t or "not authorized" in t or "access denied" in t or "privacy" in t:
        return "denied"
    if "401" in t or "unauthorized" in t or "connection refused" in t or "timed out" in t or "no route" in t \
            or "name or service not known" in t or "network is unreachable" in t:
        return "network"
    if ("no such file" in t or "no such device" in t or "could not find" in t or "not found" in t
            or "cannot open" in t or "i/o error" in t or "invalid argument" in t or "error opening input" in t):
        return "missing"
    return ""


def error_for(device: Any, text: str, cams: list[dict[str, Any]] | None = None) -> CameraError:
    why = classify_error(text)
    if why == "busy":
        return CameraError(busy_message(device))
    if why == "denied":
        return CameraError(f"this computer doesn't allow EDGE to use {describe_device(device)}: allow camera access "
                           "for the terminal / Python in the system's privacy settings (macOS: System Settings › "
                           "Privacy & Security › Camera; Windows: Settings › Privacy › Camera)")
    if why == "network" or parse_device(device)[0] == "url":
        return CameraError(missing_message(device, cams))
    if why == "missing":
        return CameraError(missing_message(device, cams))
    last = " ".join(text.strip().splitlines()[-2:])[:300]
    return CameraError(f"{describe_device(device)} could not be opened" + (f": {last}" if last else ""))


# ============================================================================ capture backends
class Capture:
    """Reads pictures from a camera. ``open()`` sets width, height, fps; ``read()`` blocks until the next picture and
    returns (rgb bytes, camera time in s or None), or None when the camera stopped."""
    name = "base"

    def __init__(self, device: Any, width: int, height: int, fps: float):
        self.device, self.width, self.height, self.fps = device, int(width), int(height), float(fps)

    def open(self) -> None:
        pass

    def read(self) -> tuple[bytes, float | None] | None:  # pragma: no cover - abstract
        raise NotImplementedError

    def close(self) -> None:
        pass


def _cv_api(cv2: Any) -> int:  # pragma: no cover - needs OpenCV
    if sys.platform.startswith("win"):
        return getattr(cv2, "CAP_DSHOW", 0)
    if sys.platform == "darwin":
        return getattr(cv2, "CAP_AVFOUNDATION", 0)
    return getattr(cv2, "CAP_V4L2", 0)


class OpenCVCapture(Capture):  # pragma: no cover - needs OpenCV and a camera
    name = "opencv"

    def open(self) -> None:
        try:
            import cv2
        except ImportError as e:
            raise CameraError(f"OpenCV is not installed: {INSTALL_HINT}") from e
        self.cv2 = cv2
        kind, v = parse_device(self.device)
        if kind == "name":
            hit = next((c for c in list_cameras() if str(c.get("name", "")).lower() == v.lower()
                        or v.lower() in str(c.get("name", "")).lower()), None)
            if hit is None:
                raise CameraError(missing_message(self.device))
            v = int(hit["index"]) if str(hit.get("device", "")).isdigit() or hit.get("source") != "v4l2" else hit["device"]
            kind = "index" if isinstance(v, int) else "path"
        if kind == "lavfi":
            raise CameraError("FFmpeg's test picture needs the ffmpeg backend (backend: ffmpeg)")
        cap = cv2.VideoCapture(v) if kind == "url" else cv2.VideoCapture(v, _cv_api(cv2))
        if not cap.isOpened():
            cap.release()
            raise CameraError(missing_message(self.device) if kind != "url" else missing_message(self.device))
        if kind != "url":
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            cap.set(cv2.CAP_PROP_FPS, self.fps)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            # opened but no picture: another program has the camera (OpenCV doesn't say so more clearly)
            raise CameraError(busy_message(self.device) if kind != "url" else missing_message(self.device))
        self.cap = cap
        self.height, self.width = int(frame.shape[0]), int(frame.shape[1])
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        if 0 < fps < 1000:
            self.fps = fps
        self._first = frame

    def read(self) -> tuple[bytes, float | None] | None:
        frame = self._first
        if frame is not None:
            self._first = None
        else:
            ok, frame = self.cap.read()
            if not ok or frame is None:
                return None
        if frame.shape[0] != self.height or frame.shape[1] != self.width:
            frame = self.cv2.resize(frame, (self.width, self.height))
        ms = float(self.cap.get(self.cv2.CAP_PROP_POS_MSEC) or 0.0)
        return self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2RGB).tobytes(), (ms / 1e3 if ms > 0 else None)

    def close(self) -> None:
        cap = getattr(self, "cap", None)
        if cap is not None:
            cap.release()


def ffmpeg_input_args(device: Any, width: int, height: int, fps: float, platform: str | None = None,
                      size_hints: bool = True) -> list[str]:
    """The FFmpeg input options for a camera on this kind of computer."""
    platform = platform or sys.platform
    kind, v = parse_device(device)
    hints = ["-framerate", f"{fps:g}", "-video_size", f"{int(width)}x{int(height)}"] if size_hints else []
    if kind == "url":
        pre = ["-rtsp_transport", "tcp"] if v.lower().startswith(("rtsp://", "rtsps://")) else []
        return pre + ["-fflags", "nobuffer", "-flags", "low_delay", "-i", v]
    if kind == "lavfi":
        src = v if "=" in v else f"{v}=size={int(width)}x{int(height)}:rate={fps:g}"
        return ["-re", "-f", "lavfi", "-i", src]
    if platform == "darwin":
        name = str(v)
        return ["-f", "avfoundation"] + hints + ["-i", f"{name}:none"]
    if platform.startswith("win"):
        name = v
        if kind == "index":
            cams = list_cameras()
            hit = next((c for c in cams if int(c.get("index", -1)) == v), None)
            if hit is None:
                raise CameraError(missing_message(device, cams))
            name = hit["name"]
        return ["-f", "dshow", "-rtbufsize", "64M"] + hints + ["-i", f"video={name}"]
    path = v if kind == "path" else f"/dev/video{v}" if kind == "index" else None
    if path is None:
        cams = list_cameras()
        hit = next((c for c in cams if str(c.get("name", "")).lower() == str(v).lower()
                    or str(v).lower() in str(c.get("name", "")).lower()), None)
        if hit is None:
            raise CameraError(missing_message(device, cams))
        path = hit["device"]
    return ["-f", "v4l2"] + hints + ["-i", str(path)]


class FFmpegCapture(Capture):
    """The FFmpeg program reads the camera in its own process and sends raw RGB pictures through a pipe."""
    name = "ffmpeg"

    def __init__(self, device: Any, width: int, height: int, fps: float, ff: str | None = None):
        super().__init__(device, width, height, fps)
        self.ff = ff or ffmpeg_path()
        self.proc: subprocess.Popen | None = None
        self.stderr: list[str] = []

    def _start(self, size_hints: bool) -> None:
        args = ffmpeg_input_args(self.device, self.width, self.height, self.fps, size_hints=size_hints)
        cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-nostdin"] + args + [
            "-an", "-vf", f"scale={self.width}:{self.height}", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        self.stderr = []
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0, creationflags=_NO_WINDOW)
        proc = self.proc

        def drain() -> None:
            for line in iter(proc.stderr.readline, b""):  # type: ignore[union-attr]
                self.stderr.append(line.decode("utf-8", "replace").rstrip())
                del self.stderr[:-50]
        threading.Thread(target=drain, daemon=True, name="camera-ffmpeg-log").start()

    def open(self) -> None:
        if not self.ff:
            raise CameraError(f"FFmpeg is not installed: {INSTALL_HINT}")
        kind, _ = parse_device(self.device)
        self._start(size_hints=True)
        first = self._read_exact()
        if first is None and kind not in ("url", "lavfi"):
            err = "\n".join(self.stderr)
            if classify_error(err) not in ("busy", "denied", "missing"):
                self._kill()                     # the camera may not offer that size / rate: let it choose
                self._start(size_hints=False)
                first = self._read_exact()
        if first is None:
            err = "\n".join(self.stderr)
            self._kill()
            raise error_for(self.device, err)
        self._first: bytes | None = first

    def _read_exact(self) -> bytes | None:
        n = self.width * self.height * 3
        out = bytearray()
        stdout = self.proc.stdout if self.proc else None
        while stdout is not None and len(out) < n:
            try:
                chunk = stdout.read(n - len(out))
            except (OSError, ValueError):
                return None
            if not chunk:
                if self.proc is not None:
                    try:
                        self.proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass
                time.sleep(0.05)       # let the error message arrive
                return None
            out += chunk
        return bytes(out) if stdout is not None else None

    def read(self) -> tuple[bytes, float | None] | None:
        if self._first is not None:
            f, self._first = self._first, None
            return f, None
        data = self._read_exact()
        return (data, None) if data is not None else None

    def _kill(self) -> None:
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        for s in (p.stdout, p.stderr):
            try:
                if s:
                    s.close()
            except Exception:
                pass

    def close(self) -> None:
        self._kill()


def make_capture(device: Any, width: int, height: int, fps: float, backend: str = "auto") -> Capture:
    """The capture backend to use: ``auto`` = OpenCV when installed (FFmpeg for FFmpeg's test pictures), else FFmpeg."""
    kind, _ = parse_device(device)
    if backend == "opencv" or (backend == "auto" and have_opencv() and kind != "lavfi"):
        if not have_opencv():
            raise CameraError(f"OpenCV is not installed: {INSTALL_HINT}")
        return OpenCVCapture(device, width, height, fps)
    if not ffmpeg_path():
        raise CameraError(f"this computer can't read cameras yet: {INSTALL_HINT}")
    return FFmpegCapture(device, width, height, fps)


# ============================================================================ video writers
class VideoWriter:
    codec = ""
    path: Path

    def write(self, rgb: bytes) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def close(self) -> None:
        pass


class PngAviWriter(VideoWriter):
    """An AVI file of PNG pictures (fourcc MPNG), written with the standard library only. Lossless and large; plays
    in VLC, mpv and anything built on FFmpeg. Used when neither FFmpeg nor OpenCV is installed (the simulated camera)."""
    codec = "png"

    def __init__(self, path: Path, w: int, h: int, fps: float):
        self.path, self.w, self.h, self.fps = Path(path), w, h, fps
        self.f = self.path.open("wb")
        self.index: list[tuple[int, int]] = []
        self.max_chunk = 0
        rate, scale = int(round(fps * 1000)), 1000
        avih = struct.pack("<IIIIIIIIII16x", int(1e6 / fps), 0, 0, 0x10, 0, 0, 1, 0, w, h)
        strh = struct.pack("<4s4sIHHIIIIIIIIhhhh", b"vids", b"MPNG", 0, 0, 0, 0, scale, rate, 0, 0, 0,
                           0xFFFFFFFF, 0, 0, 0, w, h)
        strf = struct.pack("<IiiHH4sIiiII", 40, w, h, 1, 24, b"MPNG", w * h * 3, 0, 0, 0, 0)
        strl = b"strl" + self._chunk(b"strh", strh) + self._chunk(b"strf", strf)
        hdrl = b"hdrl" + self._chunk(b"avih", avih) + b"LIST" + struct.pack("<I", len(strl)) + strl
        self.f.write(b"RIFF\0\0\0\0AVI ")
        self.f.write(b"LIST" + struct.pack("<I", len(hdrl)) + hdrl)
        self.avih_frames = 12 + 8 + 4 + 8 + 16          # RIFF hdr, LIST hdr, 'hdrl', 'avih' hdr, 4 dwords
        self.strh_length = self.avih_frames - 16 + 56 + 8 + 4 + 8 + 32   # → strh dwLength
        self.movi_at = self.f.tell()
        self.f.write(b"LIST\0\0\0\0movi")

    @staticmethod
    def _chunk(fourcc: bytes, data: bytes) -> bytes:
        return fourcc + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")

    def write(self, rgb: bytes) -> None:
        data = png_rgb(self.w, self.h, rgb, 1)
        off = self.f.tell() - (self.movi_at + 8)
        self.f.write(self._chunk(b"00dc", data))
        self.index.append((off, len(data)))
        self.max_chunk = max(self.max_chunk, len(data))

    def close(self) -> None:
        if self.f.closed:
            return
        end_movi = self.f.tell()
        idx = b"".join(struct.pack("<4sIII", b"00dc", 0x10, off, n) for off, n in self.index)
        self.f.write(b"idx1" + struct.pack("<I", len(idx)) + idx)
        end = self.f.tell()
        self.f.seek(4)
        self.f.write(struct.pack("<I", end - 8))
        self.f.seek(self.avih_frames)
        self.f.write(struct.pack("<I", len(self.index)))
        self.f.seek(self.avih_frames + 12)
        self.f.write(struct.pack("<I", self.max_chunk))
        self.f.seek(self.strh_length)
        self.f.write(struct.pack("<II", len(self.index), self.max_chunk))
        self.f.seek(self.movi_at + 4)
        self.f.write(struct.pack("<I", end_movi - self.movi_at - 8))
        self.f.close()


class FFmpegWriter(VideoWriter):
    """FFmpeg encodes the pictures in its own process: H.264 in MP4 (libx264, else MPEG-4 part 2) or MJPEG in AVI."""

    def __init__(self, path: Path, w: int, h: int, fps: float, codec: str, ff: str):
        self.path, self.codec = Path(path), codec
        enc = {"h264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart"],
               "mpeg4": ["-c:v", "mpeg4", "-q:v", "4", "-pix_fmt", "yuv420p", "-movflags", "+faststart"],
               "mjpeg": ["-c:v", "mjpeg", "-q:v", "4", "-pix_fmt", "yuvj420p"]}[codec]
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{w}x{h}", "-r", f"{fps:g}", "-i", "pipe:0", "-an",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2"] + enc + [str(self.path)]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     creationflags=_NO_WINDOW)
        self.err: list[str] = []
        proc = self.proc

        def drain() -> None:
            for line in iter(proc.stderr.readline, b""):  # type: ignore[union-attr]
                self.err.append(line.decode("utf-8", "replace").rstrip())
        threading.Thread(target=drain, daemon=True, name="camera-encoder-log").start()

    def write(self, rgb: bytes) -> None:
        try:
            self.proc.stdin.write(rgb)  # type: ignore[union-attr]
        except (BrokenPipeError, OSError, ValueError) as e:
            raise CameraError("the video encoder (FFmpeg) stopped: " + (" ".join(self.err[-2:]) or str(e))) from e

    def close(self) -> None:
        try:
            self.proc.stdin.close()  # type: ignore[union-attr]
        except Exception:
            pass
        try:
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:  # pragma: no cover
            self.proc.kill()


class OpenCVWriter(VideoWriter):  # pragma: no cover - needs OpenCV
    def __init__(self, path: Path, w: int, h: int, fps: float, codec: str):
        import cv2
        import numpy as np
        self.cv2, self.np, self.w, self.h = cv2, np, w, h
        self.path, self.codec = Path(path), codec
        tries = {"h264": ["avc1", "mp4v"], "mpeg4": ["mp4v"], "mjpeg": ["MJPG"]}[codec]
        self.vw = None
        for fourcc in tries:
            vw = cv2.VideoWriter(str(self.path), cv2.VideoWriter_fourcc(*fourcc), fps, (w, h))
            if vw.isOpened():
                self.vw, self.codec = vw, {"avc1": "h264", "mp4v": "mpeg4", "MJPG": "mjpeg"}[fourcc]
                break
            vw.release()
        if self.vw is None:
            raise CameraError(f"OpenCV can't write {codec} video on this computer")

    def write(self, rgb: bytes) -> None:
        a = self.np.frombuffer(rgb, dtype=self.np.uint8).reshape(self.h, self.w, 3)[:, :, ::-1]
        self.vw.write(self.np.ascontiguousarray(a))

    def close(self) -> None:
        self.vw.release()


def open_writer(stem: Path, w: int, h: int, fps: float, codec: str = "auto",
                allow_plain: bool = True) -> VideoWriter:
    """A writer for ``stem`` + the right extension. ``codec``: auto (H.264 MP4 where available), h264, mjpeg."""
    ff = ffmpeg_path()
    want = "h264" if codec in ("auto", "h264", "", None) else "mjpeg"
    if ff:
        encs = ffmpeg_encoders(ff)
        if want == "h264":
            c = "h264" if "libx264" in encs else "mpeg4" if "mpeg4" in encs else "mjpeg"
        else:
            c = "mjpeg"
        return FFmpegWriter(stem.with_suffix(".avi" if c == "mjpeg" else ".mp4"), w, h, fps, c, ff)
    if have_opencv():  # pragma: no cover - needs OpenCV
        return OpenCVWriter(stem.with_suffix(".mp4" if want == "h264" else ".avi"), w, h, fps, want)
    if not allow_plain:
        raise CameraError(f"nothing on this computer can write video: {INSTALL_HINT}")
    return PngAviWriter(stem.with_suffix(".avi"), w, h, fps)


# ============================================================================ the recorder
@dataclass
class Frame:
    n: int                      # the camera's picture number (from 0, counting every picture it delivered)
    t: float                    # master-clock time
    camera_time: float | None
    data: bytes | None          # RGB; None = the simulated camera's picture, drawn by the recorder
    width: int
    height: int
    screen: str | None = None


FRAMES_COLS = ["frame", "camera_frame", "camera_time", "master_time", "screen"]
MARKER_COLS = ["label", "code", "master_time", "frame", "frame_time"]


class Recorder:
    """Writes one camera's video, frames.csv and markers.csv in its own thread."""

    OVERLAY_SECONDS = 0.5

    def __init__(self, folder: Path, device_id: str, fps: float, codec: str = "auto", mirror: bool = False,
                 overlay: bool = False, on_frame: Callable[[float, list[Any]], None] | None = None,
                 preview: Callable[[int, int, bytes], None] | None = None, preview_every: float = 2.0,
                 max_queue: int = 0, synthetic: bool = False):
        from .data import safe_filename
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.stem = self.folder / safe_filename(device_id)
        self.fps, self.codec_wanted, self.mirror, self.overlay = float(fps), codec, mirror, overlay
        self.synthetic = synthetic
        self.on_frame, self.preview, self.preview_every = on_frame, preview, preview_every
        self.q: queue.Queue = queue.Queue(maxsize=max_queue)
        self.writer: VideoWriter | None = None
        self.written = 0
        self.queue_drops = 0
        self.times: list[float] = []
        self.markers: list[tuple[float, str, Any]] = []
        self._flashed: set[int] = set()
        self._last_preview = -1e9
        self.error: str | None = None
        self.size: tuple[int, int] | None = None
        self.frames_path = self.stem.with_name(self.stem.name + ".frames.csv")
        self._ff = self.frames_path.open("w", newline="", encoding="utf-8", buffering=1 << 16)
        self._fw = csv.writer(self._ff)
        self._fw.writerow(FRAMES_COLS)
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"{device_id}-video-writer")
        self.thread.start()

    # ---------------------------------------------------------------- from the capture side
    def put(self, f: Frame) -> bool:
        try:
            self.q.put_nowait(f)
            return True
        except queue.Full:
            self.queue_drops += 1
            return False

    def marker(self, t: float, label: str, code: Any = None) -> None:
        with self._lock:
            self.markers.append((float(t), str(label), code))

    # ---------------------------------------------------------------- the writer thread
    def _run(self) -> None:
        while True:
            f = self.q.get()
            if f is None:
                break
            if self.error:
                continue
            try:
                self._write(f)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"

    def _write(self, f: Frame) -> None:
        w, h = f.width, f.height
        if self.writer is None:
            self.size = (w, h)
            self.writer = open_writer(self.stem, w, h, self.fps, self.codec_wanted)
        elif (w, h) != self.size:
            return            # (a camera that changes its picture size mid-session: such frames are left out)
        if f.data is None:
            buf = synthetic_frame(w, h, f.t)
            data: Any = buf
        else:
            data = f.data
        if self.mirror:
            data = mirror_rgb(bytes(data), w, h)
        if f.data is None or self.overlay:
            buf = data if isinstance(data, bytearray) else bytearray(data)
            if f.data is None:
                burn_time(buf, w, h, f.t, f.n)
            if self.overlay:
                self._draw_overlay(buf, w, h, f.t)
            data = buf
        self.writer.write(bytes(data))
        idx = self.written
        self.written += 1
        self.times.append(f.t)
        self._fw.writerow([idx, f.n, "" if f.camera_time is None else f"{f.camera_time:.6f}", f"{f.t:.6f}",
                           f.screen or ""])
        if self.on_frame is not None:
            self.on_frame(f.t, [idx, "" if f.camera_time is None else round(f.camera_time, 6)])
        if self.preview is not None and time.monotonic() - self._last_preview >= self.preview_every:
            self._last_preview = time.monotonic()
            try:
                self.preview(*_small(bytes(data), w, h))
            except Exception:
                pass

    def _draw_overlay(self, buf: bytearray, w: int, h: int, t: float) -> None:
        with self._lock:
            marks = [(i, m) for i, m in enumerate(self.markers) if m[0] <= t < m[0] + self.OVERLAY_SECONDS]
        if not marks:
            return
        scale = max(1, w // 320)
        i, (_, label, _) = marks[-1]
        draw_text(buf, w, h, 3 * scale, 3 * scale, label[:40], scale=scale, color=(255, 255, 0))
        for k, _m in marks:
            if k not in self._flashed:          # the first frame at or after the marker: a white square
                self._flashed.add(k)
                s = max(6, w // 20)
                fill_rect(buf, w, h, w - s - 2 * scale, 2 * scale, s, s, (255, 255, 255))

    # ---------------------------------------------------------------- finishing
    def close(self, timeout: float | None = 120.0) -> dict[str, Any]:
        self.q.put(None)
        self.thread.join(timeout)
        try:
            self._ff.close()
        except Exception:
            pass
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception as e:
                self.error = self.error or f"{type(e).__name__}: {e}"
        self._write_markers()
        return self.stats()

    def _write_markers(self) -> None:
        path = self.stem.with_name(self.stem.name + ".markers.csv")
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(MARKER_COLS)
            for t, label, code in sorted(self.markers, key=lambda m: m[0]):
                i = bisect.bisect_left(self.times, t)
                ok = i < len(self.times)
                w.writerow([label, "" if code is None else code, f"{t:.6f}", i if ok else "",
                            f"{self.times[i]:.6f}" if ok else ""])

    @property
    def file(self) -> Path | None:
        return self.writer.path if self.writer is not None else None

    def stats(self) -> dict[str, Any]:
        f = self.file
        return {"frames": self.written, "queue_drops": self.queue_drops,
                "file": f"{VIDEO_DIR}/{f.name}" if f else None,
                "file_bytes": f.stat().st_size if f is not None and f.exists() else 0,
                "codec": self.writer.codec if self.writer is not None else None,
                "first_time": self.times[0] if self.times else None, "last_time": self.times[-1] if self.times else None,
                "error": self.error}


def _small(data: bytes, w: int, h: int) -> tuple[int, int, bytes]:
    d, nw, nh = downscale(data, w, h, 160)
    return nw, nh, d


# ============================================================================ tables for analysis
def _read_csv(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def session_cameras(root: str | Path) -> list[dict[str, Any]]:
    """The cameras of a session folder: [{device, file, frames_file, info}] (from session.json and video/)."""
    import json
    root = Path(root)
    try:
        meta = json.loads((root / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    out = []
    devs = meta.get("devices") or {}
    seen = set()
    for did, d in devs.items():
        info = (d or {}).get("info") or {}
        if not isinstance(info, dict) or not info.get("video"):
            continue
        seen.add(did)
        out.append({"device": did, "type": d.get("type"), "info": info, "file": info.get("file"),
                    "frames_file": f"{VIDEO_DIR}/{did}.frames.csv"})
    vdir = root / VIDEO_DIR
    if vdir.is_dir():          # a session cut off before session.json was written still has its frame tables
        for p in sorted(vdir.glob("*.frames.csv")):
            did = p.name[:-len(".frames.csv")]
            if did not in seen:
                vids = [q for q in vdir.glob(f"{did}.*") if q.suffix.lower() in (".mp4", ".avi", ".webm", ".mkv")]
                out.append({"device": did, "type": "camera", "info": {},
                            "file": f"{VIDEO_DIR}/{vids[0].name}" if vids else None,
                            "frames_file": f"{VIDEO_DIR}/{p.name}"})
    return out


MANIFEST_COLS = ["session_folder", "participant", "session", "device", "file", "frames", "duration_s",
                 "fps_requested", "fps_measured", "dropped", "width", "height", "codec", "size_mb", "first_time",
                 "last_time", "frames_file", "markers_file"]


def video_manifest(sessions: Iterable[str | Path], absolute: bool = False) -> list[dict[str, Any]]:
    """One row per video file of these session folders."""
    import json
    rows = []
    for s in sessions:
        root = Path(s)
        try:
            meta = json.loads((root / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        part = meta.get("participant") or {}
        for cam in session_cameras(root):
            info = cam["info"]
            frames = _read_csv(root / cam["frames_file"])
            times = [t for t in (_num(r.get("master_time")) for r in frames) if t is not None]
            f = root / cam["file"] if cam.get("file") else None
            row = {"session_folder": root.name, "participant": part.get("participant"), "session": part.get("session"),
                   "device": cam["device"], "file": cam.get("file"), "frames": len(frames),
                   "duration_s": round(times[-1] - times[0], 3) if len(times) > 1 else 0.0,
                   "fps_requested": info.get("fps_requested"), "fps_measured": info.get("fps_measured"),
                   "dropped": info.get("dropped"), "width": info.get("width"), "height": info.get("height"),
                   "codec": info.get("codec"), "size_mb": round(f.stat().st_size / 1e6, 2) if f and f.exists() else None,
                   "first_time": round(times[0], 6) if times else None, "last_time": round(times[-1], 6) if times else None,
                   "frames_file": cam["frames_file"], "markers_file": f"{VIDEO_DIR}/{cam['device']}.markers.csv"}
            if absolute and f is not None:
                row["path"] = str(f.resolve())
            rows.append(row)
    return rows


TRIAL_FRAME_COLS = ["session_folder", "participant", "device", "file", "routine_index", "screen", "trial_key", "loop",
                    "trial", "start_time", "end_time", "first_frame", "last_frame", "frames", "video_start_s",
                    "video_end_s"]


def trial_frames(sessions: Iterable[str | Path]) -> list[dict[str, Any]]:
    """Which video frames belong to which screen of which trial: one row per screen run (trials.jsonl) and camera,
    with the first and last frame number in the video file and where that is in the video (seconds from its start,
    at the video's nominal frame rate, which is what a video player shows)."""
    import json
    out = []
    for s in sessions:
        root = Path(s)
        try:
            meta = json.loads((root / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        part = meta.get("participant") or {}
        trials = []
        try:
            for line in (root / "trials.jsonl").read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        trials.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        for cam in session_cameras(root):
            frames = _read_csv(root / cam["frames_file"])
            times = [_num(r.get("master_time")) for r in frames]
            idx = [int(r["frame"]) for r in frames if r.get("frame", "").isdigit()]
            if len(idx) != len(times):
                continue
            nominal = _num((cam["info"] or {}).get("fps_requested")) or _num((cam["info"] or {}).get("fps_camera")) or 30.0
            for row in trials:
                t0, dur = _num(row.get("routine_start")), _num(row.get("routine_duration"))
                if t0 is None:
                    continue
                t1 = t0 + (dur or 0.0)
                lo = bisect.bisect_left(times, t0 - 5e-7)        # (times in the files have 6 decimals)
                hi = bisect.bisect_left(times, t1 - 5e-7) - 1
                n = max(0, hi - lo + 1)
                loop = row.get("loop") or ""
                out.append({"session_folder": root.name, "participant": part.get("participant"), "device": cam["device"],
                            "file": cam.get("file"), "routine_index": row.get("routine_index"),
                            "screen": row.get("routine"), "trial_key": row.get("trial_key") or "", "loop": loop,
                            "trial": row.get(f"{loop}.n") if loop else "",
                            "start_time": round(t0, 6), "end_time": round(t1, 6),
                            "first_frame": idx[lo] if n else "", "last_frame": idx[hi] if n else "", "frames": n,
                            "video_start_s": round(idx[lo] / nominal, 3) if n else "",
                            "video_end_s": round((idx[hi] + 1) / nominal, 3) if n else ""})
    return out


def write_rows(path: Path, cols: list[str], rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    extra = [k for r in rows for k in r if k not in cols]
    cols = cols + list(dict.fromkeys(extra))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})
    return path


def write_video_tables(sessions: list[str | Path], out_dir: Path, prefix: str = "", absolute: bool = False) -> list[Path]:
    """``<prefix>manifest.csv`` (the video files) and ``<prefix>trial_frames.csv`` (frames per screen and trial)."""
    sessions = list(sessions)
    man = video_manifest(sessions, absolute=absolute)
    if not man:
        return []
    return [write_rows(out_dir / f"{prefix}manifest.csv", MANIFEST_COLS + (["path"] if absolute else []), man),
            write_rows(out_dir / f"{prefix}trial_frames.csv", TRIAL_FRAME_COLS, trial_frames(sessions))]


def dictionary_rows(root: str | Path) -> list[dict[str, Any]]:
    """Data dictionary entries for the camera files of a session (video/<device>.frames.csv and the tables)."""
    rows = []
    for cam in session_cameras(root):
        d = cam["device"]
        f = f"{VIDEO_DIR}/{d}.frames.csv"
        for col, desc, units in (
                ("frame", "frame number in the video file (from 0)", ""),
                ("camera_frame", "the camera's own picture count (gaps = pictures EDGE didn't record)", ""),
                ("camera_time", "the camera's timestamp of the picture, when it gives one", "s"),
                ("master_time", "when EDGE received the picture, on the master clock (the time of trials and events)", "s"),
                ("screen", "the screen that was showing", "")):
            rows.append({"column": f"{f}: {col}", "group": "camera", "description": f"{d}: {desc}", "type": "",
                         "units": units})
    return rows
