"""Gazepoint (GP3, GP3 HD, GP3 HD+) via the Open Gaze API.

Talks XML over TCP to Gazepoint Control (default 127.0.0.1:4242). No SDK required.

* every Open Gaze API data record EDGE asks for (fixation, left, right and best point of gaze, pupils in the
  camera image, eye positions in 3-D, pupil diameter in mm when Gazepoint Control offers it, cursor, user data)
  is recorded, with its validity flags;
* event markers go into the ``USER_DATA`` field, so they land *inside* Gazepoint's own data as well as in EDGE's;
  the field is cleared again once a record carried it, so a marker marks the records where it happened and
  two identical markers in a row stay two markers;
* calibration uses Gazepoint Control's own calibration window, with EDGE's 5 or 9 points, and reports the
  per-point result and Gazepoint's summary (average error, valid points);
* time base: ``TIME_TICK`` / ``TIME_TICK_FREQUENCY`` (the CPU tick counter of the computer running Gazepoint
  Control, which does not restart) when available, else ``TIME`` (seconds since the server started *or since
  the last calibration*, so EDGE joins the pieces up after a calibration); aligned to the master clock from the
  sample arrival times, with drift.

Open Gaze API reference: Gazepoint, "Open Gaze API by Gazepoint, Version 2.0" (2013),
https://www.gazept.com/dl/Gazepoint_API_v2.0.pdf — section numbers in the comments below refer to it.
"""

from __future__ import annotations

import re
import socket
import struct
import threading
import time
from typing import Any

from ..events import Marker
from . import register
from .base import Device, DeviceError
from .eyetrack_common import POOR_ERROR_DEG, GazeHold, calibration_verdict, check_window, frac_error_to_px_deg

_TAG = re.compile(r"<(REC|ACK|CAL|NACK)\b([^>]*?)/?>")
# Attribute values normally end at their closing quote. The CALIB_RESULT example of the API document (§4, §4.3)
# leaves some closing quotes out (LY1="0.50279 LV1="1"); a value also ends where the next NAME=" starts.
_ATTR = re.compile(r'(\w+)\s*=\s*"([^"]*?)(?:"|(?=\s+\w+\s*=\s*"))')

# Fields recorded from every <REC> (§5). POG coordinates are fractions of the screen, (0, 0) top left (§5.4).
REC_FIELDS = ["CNT", "TIME", "TIME_TICK",
              "FPOGX", "FPOGY", "FPOGS", "FPOGD", "FPOGID", "FPOGV",
              "LPOGX", "LPOGY", "LPOGV", "RPOGX", "RPOGY", "RPOGV",
              "BPOGX", "BPOGY", "BPOGV",
              "LPCX", "LPCY", "LPD", "LPS", "LPV", "RPCX", "RPCY", "RPD", "RPS", "RPV",
              "LEYEX", "LEYEY", "LEYEZ", "LPUPILD", "LPUPILV", "REYEX", "REYEY", "REYEZ", "RPUPILD", "RPUPILV",
              "LPMM", "LPMMV", "RPMM", "RPMMV",
              "CX", "CY", "CS", "USER"]
REC_UNITS = ["", "s", "ticks",
             "screen fraction", "screen fraction", "s", "s", "", "bool",
             "screen fraction", "screen fraction", "bool", "screen fraction", "screen fraction", "bool",
             "screen fraction", "screen fraction", "bool",
             "camera fraction", "camera fraction", "camera px", "", "bool",
             "camera fraction", "camera fraction", "camera px", "", "bool",
             "m", "m", "m", "m", "bool", "m", "m", "m", "m", "bool",
             "mm", "bool", "mm", "bool",
             "screen fraction", "screen fraction", "", ""]

# (variable, required). §3.2-3.14; ENABLE_SEND_PUPILMM (LPMM/RPMM) comes from later Gazepoint Control versions and
# is not in the 2.0 document, so a NACK for it (or any optional one) only leaves those columns empty.
ENABLE = [("ENABLE_SEND_COUNTER", False), ("ENABLE_SEND_TIME", True), ("ENABLE_SEND_TIME_TICK", False),
          ("ENABLE_SEND_POG_FIX", True), ("ENABLE_SEND_POG_LEFT", False), ("ENABLE_SEND_POG_RIGHT", False),
          ("ENABLE_SEND_POG_BEST", True), ("ENABLE_SEND_PUPIL_LEFT", False), ("ENABLE_SEND_PUPIL_RIGHT", False),
          ("ENABLE_SEND_EYE_LEFT", False), ("ENABLE_SEND_EYE_RIGHT", False), ("ENABLE_SEND_PUPILMM", False),
          ("ENABLE_SEND_CURSOR", False), ("ENABLE_SEND_USER_DATA", False)]

# Gazepoint's own default 5-point pattern (§3.22 example) and the matching 9-point grid.
CAL_POINTS = {5: [(0.5, 0.5), (0.85, 0.15), (0.85, 0.85), (0.15, 0.85), (0.15, 0.15)],
              9: [(0.5, 0.5), (0.15, 0.15), (0.5, 0.15), (0.85, 0.15), (0.15, 0.5), (0.85, 0.5),
                  (0.15, 0.85), (0.5, 0.85), (0.85, 0.85)]}
PRODUCT_RATES = {"GP3": 60.0, "GP3HD": 150.0, "GP3 HD": 150.0}
COMMON_RATES = (30.0, 60.0, 75.0, 120.0, 150.0, 220.0)


def parse_messages(buffer: str) -> tuple[list[tuple[str, dict[str, str]]], str]:
    """Split a receive buffer into complete messages; return (messages, remainder)."""
    msgs = []
    last = 0
    for m in _TAG.finditer(buffer):
        attrs = {k: v for k, v in _ATTR.findall(m.group(2))}
        if "ID" in attrs:
            attrs["ID"] = attrs["ID"].strip()       # the API document shows ID=" CALIB_START_PT" (§4)
        msgs.append((m.group(1), attrs))
        last = m.end()
    return msgs, buffer[last:]


def decode_tick_frequency(v: Any) -> float | None:
    """TIME_TICK_FREQUENCY (§3.25). The document's example FREQ="4704405731611246592" is the bit pattern of the
    double 3330093.0 (Hz) printed as an integer; accept that as well as a plain number."""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f > 0 else None
    if n > 10**12:
        try:
            d = struct.unpack("<d", struct.pack("<q", n))[0]
        except struct.error:
            return None
        return d if 1e3 <= d <= 1e11 else None
    return float(n) if n > 0 else None


def safe_user_value(value: Any) -> str:
    """A marker as a USER_DATA value: no quotes or angle brackets, which would break the XML line."""
    return re.sub(r'["<>&\r\n]', "_", str(value))[:200]


def _num(v: str | None) -> Any:
    if v is None:
        return None
    try:
        f = float(v)
        return int(f) if f.is_integer() and "." not in v and "e" not in v.lower() else f
    except ValueError:
        return v


def probe(host: str = "127.0.0.1", port: int = 4242, timeout: float = 0.5) -> dict[str, Any] | None:
    """Ask a server whether it is Gazepoint Control: {product, serial, api} when it answers the Open Gaze API,
    {} when something accepts the connection but doesn't answer, None when nothing listens."""
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return None
    out: dict[str, Any] = {}
    try:
        s.settimeout(timeout)
        s.sendall(b'<GET ID="PRODUCT_ID" />\r\n<GET ID="SERIAL_ID" />\r\n<GET ID="API_ID" />\r\n')
        buf, end = "", time.monotonic() + timeout
        while time.monotonic() < end and len(out) < 3:
            try:
                data = s.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            msgs, buf = parse_messages(buf + data.decode(errors="replace"))
            for kind, a in msgs:
                if kind == "ACK" and a.get("ID") in ("PRODUCT_ID", "SERIAL_ID", "API_ID"):
                    out[{"PRODUCT_ID": "product", "SERIAL_ID": "serial", "API_ID": "api"}[a["ID"]]] = a.get("VALUE", "")
    except OSError:
        pass
    finally:
        try:
            s.close()
        except OSError:
            pass
    return out


@register
class Gazepoint(Device):
    type_name = "gazepoint"
    description = "Gazepoint GP3 / GP3 HD eye trackers via the Open Gaze API (TCP, no SDK needed)."
    capabilities = {"stream", "gaze", "markers", "calibration"}
    options_schema = {
        "host": {"type": "str", "default": "127.0.0.1"},
        "port": {"type": "int", "default": 4242},
        "gaze_source": {"type": "choice", "choices": ["BPOG", "FPOG"], "default": "BPOG",
                        "help": "best point of gaze (BPOG) or fixation POG (FPOG) for gaze-contingent use"},
        "marker_format": {"type": "choice", "choices": ["label", "code"], "default": "label"},
        "clear_markers": {"type": "bool", "default": True,
                          "help": "empty USER_DATA again once a record carried the marker"},
        "calibration_points": {"type": "int", "default": 9, "help": "5 or 9"},
        "calibration_timeout": {"type": "float", "default": 60.0},
        "calibration_point_time": {"type": "float", "default": None,
                                   "help": "seconds per calibration point (Gazepoint's CALIBRATE_TIMEOUT); empty = Gazepoint's setting"},
        "connect_timeout": {"type": "float", "default": 5.0},
        "srate": {"type": "float", "default": None,
                  "help": "sample rate (Hz); empty = from the model (GP3 60, GP3 HD 150) and the data"},
        "hold_gaze": {"type": "float", "default": 0.15,
                      "help": "seconds a gaze position stays valid for gaze items after the eyes are lost"},
    }

    @classmethod
    def planned_streams(cls, options=None):
        o = cls.resolve_options(options or {})
        return [{"name": "gaze", "kind": "Gaze", "channels": REC_FIELDS, "srate": o.get("srate"),
                 "what": "fixation, left, right and best gaze point, pupil size of both eyes (camera px and mm), "
                         "eye positions, cursor, user data (markers)"}]

    @classmethod
    def validate_options(cls, spec, exp):
        from ..model import Issue
        out = []
        n = (getattr(spec, "options", None) or {}).get("calibration_points")
        if n is not None and n not in (5, 9):
            out.append(Issue("warning", f"devices.{spec.id}.calibration_points",
                             f"Gazepoint calibration uses 5 or 9 points, not {n}; EDGE will use 9"))
        return out

    # ---------------------------------------------------------------- connection
    def connect(self) -> None:
        host, port = self.options["host"], int(self.options["port"])
        try:
            self.sock = socket.create_connection((host, port), timeout=float(self.options["connect_timeout"]))
        except OSError as e:
            raise DeviceError(f"cannot reach Gazepoint Control at {host}:{port} ({e}). Is Gazepoint Control "
                              "running (and, on another computer, is its port open in the firewall)?") from e
        self.sock.settimeout(0.05)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._send_lock = threading.Lock()
        self._user_lock = threading.Lock()
        self._buf = ""
        self._acks: dict[str, tuple[str, dict[str, str]]] = {}
        self._cal: list[dict[str, str]] = []
        self._streaming = False
        self.lost: str | None = None
        self._gaze = GazeHold(float(self.options.get("hold_gaze") or 0))
        self._user_pending: str | None = None
        self._tbase: str | None = None
        self._t_prev: float | None = None
        self._t_off = 0.0
        self._time_resets = 0
        self._rate_times: list[float] = []
        self._rec_count = 0
        self.not_available: list[str] = []
        self.product = self.serial = self.api = ""
        self.screen: dict[str, Any] = {}
        self.tick_freq: float | None = None
        self.last_calibration: dict[str, Any] | None = None
        try:
            self._setup()
        except Exception:
            try:
                self.sock.close()
            except OSError:
                pass
            raise
        srate = self.options.get("srate") or PRODUCT_RATES.get(self.product.upper().replace("+", ""), 0) or 60.0
        self.add_stream("gaze", REC_FIELDS, float(srate), "Gaze", units=REC_UNITS,
                        coordinates="FPOG/LPOG/RPOG/BPOG x, y: fraction of the screen (0-1) from its top-left corner, "
                                    "+y down; pupil diameter LPMM/RPMM in mm, LPD/RPD in camera pixels; "
                                    "LEYE/REYE in metres from the camera",
                        time_base_source="TIME_TICK/TIME_TICK_FREQUENCY, else TIME (joined across calibrations)")
        check_window(self)
        self.connected = True

    def _setup(self) -> None:
        self.command("SET", "ENABLE_SEND_DATA", STATE=0)       # quiet while we configure (§3.1)
        ids = ["ENABLE_SEND_DATA"]
        for var, _ in ENABLE:
            self.command("SET", var, STATE=1)
            ids.append(var)
        answers = self._wait_many(ids, timeout=max(2.0, float(self.options["connect_timeout"])))
        host, port = self.options["host"], self.options["port"]
        if not answers:
            raise DeviceError(f"something at {host}:{port} accepted the connection but does not answer like Gazepoint "
                              "Control (no ACK to the Open Gaze API commands): check the port number")
        for var, required in ENABLE:
            kind = answers.get(var, ("", {}))[0]
            if kind != "ACK":
                if required:
                    raise DeviceError(f"Gazepoint Control refused {var} ({kind or 'no answer'}); EDGE needs it to "
                                      "record gaze. Update Gazepoint Control?")
                self.not_available.append(var)
        for var in ("PRODUCT_ID", "SERIAL_ID", "API_ID", "TIME_TICK_FREQUENCY", "SCREEN_SIZE"):
            self.command("GET", var)
        got = self._wait_many(["PRODUCT_ID", "SERIAL_ID", "API_ID", "TIME_TICK_FREQUENCY", "SCREEN_SIZE"], timeout=1.5)
        a = {k: v[1] for k, v in got.items() if v[0] == "ACK"}
        self.product = a.get("PRODUCT_ID", {}).get("VALUE", "")
        self.serial = a.get("SERIAL_ID", {}).get("VALUE", "")
        self.api = a.get("API_ID", {}).get("VALUE", "")
        self.tick_freq = decode_tick_frequency(a.get("TIME_TICK_FREQUENCY", {}).get("FREQ"))
        ss = a.get("SCREEN_SIZE", {})
        if ss:
            self.screen = {k.lower(): _num(ss.get(k)) for k in ("X", "Y", "WIDTH", "HEIGHT") if k in ss}

    # ---------------------------------------------------------------- protocol
    def command(self, verb: str, id: str, **attrs: Any) -> None:
        from xml.sax.saxutils import quoteattr
        a = "".join(f" {k}={quoteattr(str(v))}" for k, v in attrs.items())
        line = f'<{verb} ID={quoteattr(str(id))}{a} />\r\n'.encode()        # §2.4: each line ends with CR LF
        lock = getattr(self, "_send_lock", None)
        if lock is None:
            self.sock.sendall(line)
            return
        with lock:
            self.sock.sendall(line)

    def _read(self) -> None:
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return
        if not data:
            raise DeviceError("Gazepoint Control closed the connection")
        arrival = self.clock()
        self._buf += data.decode(errors="replace")
        if len(self._buf) > 1_000_000:        # a stream that never closes a tag must not eat memory
            self._buf = self._buf[-100_000:]
        msgs, self._buf = parse_messages(self._buf)
        for kind, attrs in msgs:
            if kind == "REC":
                self._on_rec(attrs, arrival)
            elif kind in ("ACK", "NACK"):
                self._acks[attrs.get("ID", "")] = (kind, attrs)
            elif kind == "CAL":
                self._cal.append(attrs)

    def _device_time(self, a: dict[str, str]) -> float | None:
        if self._tbase is None:
            self._tbase = "TIME_TICK" if self.tick_freq and a.get("TIME_TICK") else "TIME"
        if self._tbase == "TIME_TICK":
            try:
                return int(a["TIME_TICK"]) / self.tick_freq      # type: ignore[operator]
            except (KeyError, ValueError, TypeError):
                return None
        try:
            raw = float(a["TIME"])
        except (KeyError, ValueError):
            return None
        # TIME counts "since the last system initialization or calibration" (§5.2): join the pieces up.
        if self._t_prev is not None and raw < self._t_prev - 0.5:
            step = 1.0 / float(self.streams["gaze"].srate or 60.0)
            self._t_off += self._t_prev - raw + step
            self._time_resets += 1
        self._t_prev = raw
        return raw + self._t_off

    def _on_rec(self, a: dict[str, str], arrival: float) -> None:
        if not self._streaming:
            return
        t = self._device_time(a)
        if t is None:
            return
        values = [_num(a.get(f)) for f in REC_FIELDS]
        self.emit("gaze", t, values, arrival=arrival)
        self._rec_count += 1
        if not self.options.get("srate") and self._rec_count <= 120:
            self._rate_times.append(t)
            if self._rec_count == 120:
                self._update_rate()
        src = self.options["gaze_source"]
        if a.get(f"{src}V") == "1":
            try:
                self._gaze.set(float(a[f"{src}X"]), float(a[f"{src}Y"]))
            except (KeyError, ValueError):
                pass
        if self._user_pending is not None and self.options.get("clear_markers", True):
            with self._user_lock:            # a marker sent meanwhile must not be cleared before a record has it
                if a.get("USER") == self._user_pending:
                    self._user_pending = None
                    try:
                        self.command("SET", "USER_DATA", VALUE="")
                    except OSError:
                        pass

    def _update_rate(self) -> None:
        ts = self._rate_times
        d = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
        if len(d) < 10:
            return
        est = 1.0 / d[len(d) // 2]
        snap = min(COMMON_RATES, key=lambda r: abs(r - est))
        rate = snap if abs(snap - est) / snap < 0.1 else round(est, 1)
        st = self.streams["gaze"]
        if abs(rate - float(st.srate or 0)) / rate > 0.1:
            st.srate = rate
            from collections import deque
            self._qbuf["gaze"] = deque(self._qbuf.get("gaze") or [], maxlen=max(16, int(rate * self.QUALITY_SECONDS)))

    def _wait_ack(self, id: str, timeout: float = 2.0) -> dict[str, str] | None:
        got = self._wait_many([id], timeout)
        kind, attrs = got.get(id, ("", None))
        return attrs if kind == "ACK" else None

    def _wait_many(self, ids: list[str], timeout: float) -> dict[str, tuple[str, dict[str, str]]]:
        end = time.monotonic() + timeout
        out: dict[str, tuple[str, dict[str, str]]] = {}
        while time.monotonic() < end:
            for i in ids:
                if i not in out and i in self._acks:
                    out[i] = self._acks.pop(i)
            if len(out) == len(ids) or self.lost:
                break
            if not self.recording:
                self._read()
            else:
                time.sleep(0.002)
        return out

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._streaming = True
        self.command("SET", "ENABLE_SEND_DATA", STATE=1)
        self.recording = True
        self._t_start = self.clock()
        self.spawn(self._reader)

    def _reader(self) -> None:
        while not self.should_stop:
            try:
                self._read()
            except (DeviceError, OSError) as e:
                if not self.should_stop:
                    self._on_lost(str(e))
                return

    def _on_lost(self, reason: str) -> None:
        n = self.n_samples.get("gaze", 0)
        t = self.clock() - getattr(self, "_t_start", self.clock())
        self.lost = (f"the connection to Gazepoint Control was lost {t:.1f} s into the recording ({reason}); "
                     f"the {n} gaze samples recorded until then are kept, later markers are only in events.jsonl. "
                     "Check that Gazepoint Control is still running and the tracker's USB cable is plugged in")
        self.errors.append(self.lost)
        if self.session is not None:
            try:
                self.session.log(f"[edge] WARNING {self.id}: {self.lost}")
            except Exception:
                pass

    def stop(self) -> None:
        self._streaming = False          # records still in flight are not part of the session any more
        if self.connected and not self.lost:
            try:
                self.command("SET", "ENABLE_SEND_DATA", STATE=0)
            except OSError:
                pass
        self.recording = False

    def close(self) -> None:
        super().close()
        try:
            self.sock.close()
        except Exception:
            pass

    def send_marker(self, marker: Marker) -> None:
        if self.lost:
            return            # reported once when the connection went; events.jsonl still has the marker
        value = marker.code if self.options["marker_format"] == "code" and marker.code is not None else marker.label
        value = safe_user_value(value)
        # §3.23 / §5.13: USER_DATA is stamped into the following <REC> records (USER) inside Gazepoint's data too.
        # It is one variable: a second marker before a record carried the first would replace it, so both are
        # sent together ("box_on|roi.enter"), as Tobii's marker column does.
        with self._user_lock:
            if self._user_pending and self.options.get("clear_markers", True):
                value = safe_user_value(f"{self._user_pending}|{value}")
            self._user_pending = value
            self.command("SET", "USER_DATA", VALUE=value)

    def latest_gaze(self):
        g = self._gaze.get()
        return None if g is None else self.norm_to_window(*g)

    def calibrate(self, session) -> dict[str, Any]:
        """Run Gazepoint's built-in calibration (shown by Gazepoint Control on the participant screen), §4."""
        n = int(self.options["calibration_points"] or 9)
        pts = CAL_POINTS.get(n, CAL_POINTS[9])
        self._cal.clear()
        self.command("SET", "CALIBRATE_CLEAR")                # empties the point list (§3.20) ...
        self._wait_ack("CALIBRATE_CLEAR", 1.0)
        for x, y in pts:                                      # ... so add EDGE's points (§3.22)
            self.command("SET", "CALIBRATE_ADDPOINT", X=f"{x:.5f}", Y=f"{y:.5f}")
            self._wait_ack("CALIBRATE_ADDPOINT", 1.0)
        if self.options.get("calibration_point_time"):
            self.command("SET", "CALIBRATE_TIMEOUT", VALUE=float(self.options["calibration_point_time"]))
            self._wait_ack("CALIBRATE_TIMEOUT", 1.0)
        self.command("SET", "CALIBRATE_SHOW", STATE=1)
        self.command("SET", "CALIBRATE_START", STATE=1)
        log = getattr(session, "log", None) if session is not None else None
        end = time.monotonic() + float(self.options["calibration_timeout"])
        result, aborted, seen = None, False, 0
        while time.monotonic() < end and not self.lost:
            if not self.recording:
                try:
                    self._read()
                except (DeviceError, OSError) as e:
                    self._on_lost(str(e))
                    break
            else:
                time.sleep(0.01)
            for c in self._cal[seen:]:
                if c.get("ID") == "CALIB_RESULT_PT" and log:
                    log(f"[edge] {self.id}: calibration point {c.get('PT')} done")
            seen = len(self._cal)
            result = next((c for c in self._cal if c.get("ID") == "CALIB_RESULT"), None)
            if result:
                break
            if session is not None and getattr(session, "backend", None) is not None and session.backend.check_escape():
                aborted = True
                break
        if self.lost:
            res = {"result": "failed", "n_points": len(pts), "error": "connection lost during calibration"}
            res["message"] = calibration_verdict(self.id, res)
            return res
        if not result:
            try:
                self.command("SET", "CALIBRATE_START", STATE=0)
            except OSError:
                pass
        try:
            self.command("SET", "CALIBRATE_SHOW", STATE=0)
        except OSError:
            pass
        if not result:
            res = {"result": "aborted" if aborted else "timeout_or_aborted", "n_points": len(pts)}
            res["message"] = calibration_verdict(self.id, res)
            self.last_calibration = res
            return res
        self.command("GET", "CALIBRATE_RESULT_SUMMARY")      # §3.19
        summary = self._wait_ack("CALIBRATE_RESULT_SUMMARY", 2.0) or {}
        res = self.summarize_calibration(result, summary)
        self.last_calibration = res
        return res

    def summarize_calibration(self, result: dict[str, str], summary: dict[str, str]) -> dict[str, Any]:
        points, errs = [], []
        for i in range(1, 17):
            if f"CALX{i}" not in result:
                continue
            p = {k: _num(result.get(f"{k}{i}")) for k in ("CALX", "CALY", "LX", "LY", "LV", "RX", "RY", "RV")}
            e_eyes = []
            for ex, ey, ev in (("LX", "LY", "LV"), ("RX", "RY", "RV")):
                if p.get(ev) == 1 and isinstance(p.get(ex), (int, float)) and isinstance(p.get(ey), (int, float)):
                    e_eyes.append(frac_error_to_px_deg(self, p[ex] - p["CALX"], p[ey] - p["CALY"]))
            if e_eyes:
                p["error_px"] = round(sum(e[0] for e in e_eyes) / len(e_eyes), 1)
                p["error_deg"] = round(sum(e[1] for e in e_eyes) / len(e_eyes), 3)
                errs.append((p["error_px"], p["error_deg"]))
            p["valid"] = int(bool(e_eyes))
            points.append(p)
        valid = sum(p["valid"] for p in points)
        if summary.get("VALID_POINTS") not in (None, ""):
            try:
                valid = int(float(summary["VALID_POINTS"]))
            except ValueError:
                pass
        res: dict[str, Any] = {"points": points, "n_points": len(points), "valid_points": valid}
        if errs:
            res["mean_error_px"] = round(sum(e[0] for e in errs) / len(errs), 1)
            res["mean_error_deg"] = round(sum(e[1] for e in errs) / len(errs), 3)
        if summary.get("AVE_ERROR") not in (None, ""):
            res["gazepoint_average_error"] = _num(summary["AVE_ERROR"])   # Gazepoint's own figure (§3.19)
        if not points or valid == 0:
            res["result"] = "failed"
        elif valid < len(points) or (res.get("mean_error_deg") or 0) > POOR_ERROR_DEG:
            res["result"] = "poor"
        else:
            res["result"] = "ok"
        res["message"] = calibration_verdict(self.id, res)
        return res

    def info(self) -> dict[str, Any]:
        out: dict[str, Any] = {"host": self.options["host"], "port": self.options["port"]}
        for k in ("product", "serial", "api"):
            if getattr(self, k, ""):
                out[k] = getattr(self, k)
        if getattr(self, "screen", None):
            out["screen"] = f"{self.screen.get('width')}x{self.screen.get('height')}"
        if "gaze" in self.streams:
            out["rate"] = self.streams["gaze"].srate
        if getattr(self, "tick_freq", None):
            out["time_base"] = "TIME_TICK"
        if getattr(self, "not_available", None):
            out["not_available"] = ", ".join(v.replace("ENABLE_SEND_", "") for v in self.not_available)
        return out
