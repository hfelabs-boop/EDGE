"""Tobii Pro screen-based eye trackers (Spectrum, Fusion, Spark, Nano; older X3/X2/TX300/T-series with SDK < 2.0)
through the Tobii Pro SDK (``pip install tobii-research``).

Consumer trackers (Tobii Eye Tracker 4C, 5, 5L) and Tobii Pro Glasses are *not* supported by the Pro SDK
(Tobii Pro SDK documentation, "Eye tracker compatibility"); ``find_all_eyetrackers()`` does not see them.

Gaze samples carry ``device_time_stamp`` (the tracker's clock) and ``system_time_stamp`` (this computer's clock,
microseconds, the SDK's drift-compensated mapping of the device clock: "Timestamps and timing"). EDGE maps
``system_time_stamp`` onto its master clock with round-trip probes of ``get_system_time_stamp()`` (re-probed
every few seconds, so drift is fitted), and keeps the SDK's own time-synchronization packets
(``EYETRACKER_TIME_SYNCHRONIZATION_DATA``) in a separate stream for post-processing.

Calibration uses ``ScreenBasedCalibration`` with targets drawn by EDGE in the experiment window
(enter_calibration_mode → collect_data per point, one retry → compute_and_apply → leave_calibration_mode).

The gaze callback runs on the SDK's thread at the tracker's rate (60-1200 Hz) and only stores the sample;
nothing in it touches the window, so the frame loop is not slowed down.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from typing import Any

from ..events import Marker
from ..sync import RoundTripSync
from . import register
from .base import Device, DeviceError
from .eyetrack_common import POOR_ERROR_DEG, GazeHold, calibration_verdict, check_window, frac_error_to_px_deg

GAZE_FIELDS = ["device_time_stamp", "system_time_stamp",
               "left_x", "left_y", "left_valid", "right_x", "right_y", "right_valid",
               "left_pupil", "left_pupil_valid", "right_pupil", "right_pupil_valid",
               "left_origin_z", "right_origin_z", "left_origin_valid", "right_origin_valid", "marker"]
GAZE_UNITS = ["us", "us", "screen fraction", "screen fraction", "bool", "screen fraction", "screen fraction", "bool",
              "mm", "bool", "mm", "bool", "mm", "mm", "bool", "bool", ""]
SYNC_FIELDS = ["system_request_time_stamp", "device_time_stamp", "system_response_time_stamp"]
EXTERNAL_FIELDS = ["device_time_stamp", "system_time_stamp", "value", "change_type"]

NOT_SUPPORTED = ("Tobii consumer trackers (Eye Tracker 4C, 5, 5L) and Tobii Pro Glasses are not supported by the "
                 "Tobii Pro SDK")


def _sdk_install_hint() -> str:
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    note = "" if v == "3.10" else (f"; the current tobii-research release only installs on 64-bit Python 3.10, and "
                                   f"this is Python {v}, so run EDGE with Python 3.10 for Tobii")
    return f"Tobii Pro SDK not installed: pip install tobii-research{note}"


def _err_name(e: BaseException) -> str:
    return type(e).__name__


@register
class TobiiPro(Device):
    type_name = "tobii"
    description = "Tobii Pro screen-based eye trackers (Spectrum, Fusion, Spark, Nano) via the Tobii Pro SDK."
    capabilities = {"stream", "gaze", "calibration", "markers"}
    requires = ["tobii_research"]
    options_schema = {
        "address": {"type": "str", "default": "", "help": "tobii-prp://... address; empty = first tracker found"},
        "serial": {"type": "str", "default": "", "help": "select tracker by serial number"},
        "frequency": {"type": "float", "default": None,
                      "help": "gaze output frequency (Hz), one the tracker offers; empty = its current setting"},
        "license_file": {"type": "str", "default": "", "help": "license file for trackers that need one"},
        "calibration_points": {"type": "list",
                               "default": [[0.5, 0.5], [0.1, 0.1], [0.1, 0.9], [0.9, 0.1], [0.9, 0.9]]},
        "eye": {"type": "choice", "choices": ["average", "left", "right"], "default": "average"},
        "external_signal": {"type": "bool", "default": False,
                            "help": "also record the tracker's TTL sync input (Spectrum, Fusion)"},
        "hold_gaze": {"type": "float", "default": 0.15,
                      "help": "seconds a gaze position stays valid for gaze items after the eyes are lost"},
    }

    @classmethod
    def planned_streams(cls, options=None):
        o = cls.resolve_options(options or {})
        out = [{"name": "gaze", "kind": "Gaze", "channels": GAZE_FIELDS, "srate": o.get("frequency"),
                "what": "gaze position, validity and pupil size of both eyes, eye distance, markers"},
               {"name": "time_sync", "kind": "Clock", "channels": SYNC_FIELDS, "srate": 0,
                "what": "the Tobii SDK's clock-synchronization packets (for re-doing the alignment)"}]
        if o.get("external_signal"):
            out.append({"name": "external", "kind": "Markers", "channels": EXTERNAL_FIELDS, "srate": 0,
                        "what": "changes of the tracker's TTL sync input"})
        return out

    # ---------------------------------------------------------------- connection
    def connect(self) -> None:
        try:
            import tobii_research as tr
        except ImportError as e:
            raise DeviceError(_sdk_install_hint()) from e
        self.tr = tr
        if self.options["address"]:
            try:
                et = tr.EyeTracker(self.options["address"])
            except Exception as e:
                raise DeviceError(f"cannot connect to the Tobii eye tracker at {self.options['address']} "
                                  f"({_err_name(e)}: {e}); check the address in Tobii Pro Eye Tracker Manager") from e
        else:
            try:
                found = tuple(tr.find_all_eyetrackers())
            except Exception as e:
                raise DeviceError(f"searching for Tobii eye trackers failed ({_err_name(e)}: {e})") from e
            if self.options["serial"]:
                serials = [getattr(f, "serial_number", "?") for f in found]
                found = tuple(f for f in found if f.serial_number == self.options["serial"])
                if not found:
                    raise DeviceError(f"no Tobii eye tracker with serial {self.options['serial']} "
                                      f"(found: {', '.join(serials) or 'none'})")
            if not found:
                raise DeviceError("no Tobii Pro eye tracker found: check the USB/network cable and that Tobii Pro Eye "
                                  "Tracker Manager sees it (close Eye Tracker Manager afterwards). " + NOT_SUPPORTED + ".")
            et = found[0]
        self.et = et
        if self.options["license_file"]:
            try:
                with open(self.options["license_file"], "rb") as f:
                    key = f.read()
            except OSError as e:
                raise DeviceError(f"cannot read the Tobii license file: {e}") from e
            failed = et.apply_licenses([tr.LicenseKey(key)])
            if failed:
                why = ", ".join(str(getattr(x, "validation_result", x)) for x in failed)
                raise DeviceError(f"the Tobii eye tracker rejected the license ({why})")
        want = self.options.get("frequency")
        if want:
            try:
                offered = [float(x) for x in et.get_all_gaze_output_frequencies()]
            except Exception:
                offered = []
            if offered and not any(abs(float(want) - f) < 0.5 for f in offered):
                raise DeviceError(f"the {et.model} can't sample at {float(want):g} Hz; it offers "
                                  f"{', '.join(f'{f:g}' for f in offered)} Hz")
            match = min(offered, key=lambda f: abs(f - float(want))) if offered else float(want)
            try:
                et.set_gaze_output_frequency(match)
            except Exception as e:
                raise DeviceError(f"setting the Tobii frequency to {match:g} Hz failed ({_err_name(e)}: {e})") from e
        self.srate = float(et.get_gaze_output_frequency())
        try:
            da = et.get_display_area()
            self.display_area = {"width_mm": round(float(da.width), 1), "height_mm": round(float(da.height), 1)}
        except Exception:
            self.display_area = {}
        self.add_stream("gaze", GAZE_FIELDS, self.srate, "Gaze", units=GAZE_UNITS,
                        coordinates="x, y: fraction of the active display area (0-1) from its top-left corner, +y "
                                    "down; pupil diameter and eye distance (origin_z) in mm; time stamps in "
                                    "microseconds (system_time_stamp: this computer's clock)")
        self.add_stream("time_sync", SYNC_FIELDS, 0.0, "Clock", units=["us", "us", "us"])
        if self.options.get("external_signal"):
            self.add_stream("external", EXTERNAL_FIELDS, 0.0, "Markers", units=["us", "us", "", ""])
        self.rt_sync = RoundTripSync(lambda: tr.get_system_time_stamp() / 1e6, self.clock)
        self.rt_sync.probe(50)
        self._last_probe = time.monotonic()
        self._gaze = GazeHold(float(self.options.get("hold_gaze") or 0))
        self._pending_marker = ""
        self._marker_lock = threading.Lock()
        self._subs: list[tuple[str, Any]] = []
        self.lost: str | None = None
        self.notes: list[str] = []
        self.last_calibration: dict[str, Any] | None = None
        check_window(self)
        self.connected = True

    # ---------------------------------------------------------------- data callbacks (SDK thread)
    def _on_gaze(self, g: dict[str, Any]) -> None:
        lx, ly = g["left_gaze_point_on_display_area"]
        rx, ry = g["right_gaze_point_on_display_area"]
        lv, rv = g["left_gaze_point_validity"], g["right_gaze_point_validity"]
        if self._pending_marker:
            with self._marker_lock:
                marker, self._pending_marker = self._pending_marker, ""
        else:
            marker = ""
        lo = g.get("left_gaze_origin_in_user_coordinate_system") or (None, None, None)
        ro = g.get("right_gaze_origin_in_user_coordinate_system") or (None, None, None)
        values = [g["device_time_stamp"], g["system_time_stamp"], lx, ly, lv, rx, ry, rv,
                  g["left_pupil_diameter"], g["left_pupil_validity"], g["right_pupil_diameter"],
                  g["right_pupil_validity"], lo[2], ro[2], g.get("left_gaze_origin_validity"),
                  g.get("right_gaze_origin_validity"), marker]
        self.emit("gaze", g["system_time_stamp"] / 1e6, values, sync=False)
        eye = self.options["eye"]
        okl = lv and eye != "right" and lx == lx
        okr = rv and eye != "left" and rx == rx
        if okl and okr:
            self._gaze.set((lx + rx) / 2, (ly + ry) / 2)
        elif okl:
            self._gaze.set(lx, ly)
        elif okr:
            self._gaze.set(rx, ry)

    def _on_sync(self, d: dict[str, Any]) -> None:
        self.emit("time_sync", d["system_request_time_stamp"] / 1e6,
                  [d["system_request_time_stamp"], d["device_time_stamp"], d["system_response_time_stamp"]], sync=False)

    def _on_external(self, d: dict[str, Any]) -> None:
        self.emit("external", d["system_time_stamp"] / 1e6,
                  [d["device_time_stamp"], d["system_time_stamp"], d["value"], d["change_type"]], sync=False)

    def _on_connection_lost(self, d: dict[str, Any]) -> None:
        n = self.n_samples.get("gaze", 0)
        t = self.clock() - getattr(self, "_t_start", self.clock())
        self.lost = (f"the Tobii eye tracker's connection was lost {t:.1f} s into the recording; the {n} gaze samples "
                     "recorded until then are kept. Check the tracker's cable and power; if it comes back, recording "
                     "continues by itself")
        self.errors.append(self.lost)
        self._log(self.lost)

    def _on_connection_restored(self, d: dict[str, Any]) -> None:
        if self.lost:
            t = self.clock() - getattr(self, "_t_start", self.clock())
            msg = f"the Tobii eye tracker's connection came back {t:.1f} s into the recording"
            self.notes.append(msg)
            self.errors.append(msg + " (the samples in between are missing)")
            self._log(msg)
            self.lost = None

    def _on_overflow(self, d: dict[str, Any]) -> None:
        msg = (f"the Tobii SDK's buffer overflowed ({d.get('notification_source_stream', 'a stream')}): some samples "
               "were lost because the computer was too busy; close other programs or lower the frequency")
        if msg not in self.errors:
            self.errors.append(msg)
            self._log(msg)

    def _on_stream_error(self, d: dict[str, Any]) -> None:
        msg = f"Tobii stream error: {d.get('error', '')} {d.get('message', '')}".strip()
        if msg not in self.errors and len(self.errors) < 50:
            self.errors.append(msg)

    def _log(self, msg: str) -> None:
        if self.session is not None:
            try:
                self.session.log(f"[edge] WARNING {self.id}: {msg}")
            except Exception:
                pass

    # ---------------------------------------------------------------- lifecycle
    def _subscribe(self, what: str, cb: Any) -> None:
        const = getattr(self.tr, what, None)
        if const is None:
            return
        self.et.subscribe_to(const, cb, as_dictionary=True)
        self._subs.append((const, cb))

    def start(self) -> None:
        tr = self.tr
        for what, cb in (("EYETRACKER_NOTIFICATION_CONNECTION_LOST", self._on_connection_lost),
                         ("EYETRACKER_NOTIFICATION_CONNECTION_RESTORED", self._on_connection_restored),
                         ("EYETRACKER_NOTIFICATION_STREAM_BUFFER_OVERFLOW", self._on_overflow),
                         ("EYETRACKER_STREAM_ERRORS", self._on_stream_error),
                         ("EYETRACKER_TIME_SYNCHRONIZATION_DATA", self._on_sync)):
            try:
                self._subscribe(what, cb)
            except Exception:
                pass            # optional extras; gaze data is what matters
        if self.options.get("external_signal"):
            caps = getattr(self.et, "device_capabilities", ()) or ()
            if getattr(tr, "CAPABILITY_HAS_EXTERNAL_SIGNAL", None) in caps:
                self._subscribe("EYETRACKER_EXTERNAL_SIGNAL", self._on_external)
            else:
                self.notes.append(f"the {self.et.model} has no external signal input")
        self._t_start = self.clock()
        try:
            self._subscribe("EYETRACKER_GAZE_DATA", self._on_gaze)
        except Exception as e:
            lic = "License" in _err_name(e)
            raise DeviceError(f"the Tobii eye tracker refused to send gaze data ({_err_name(e)}: {e})"
                              + ("; this tracker needs a license: set license_file" if lic else "")) from e
        self.recording = True

    def poll(self) -> None:
        # a few cheap probes every few seconds keep the drift estimate fresh during long sessions
        if self.recording and time.monotonic() - self._last_probe >= 2.0:
            self._last_probe = time.monotonic()
            try:
                self.rt_sync.probe(3)
            except Exception:
                pass

    def stop(self) -> None:
        for const, cb in reversed(self._subs):
            try:
                self.et.unsubscribe_from(const, cb)
            except Exception:
                pass
        self._subs = []
        self.recording = False

    def finalize_clock(self):
        try:
            self.rt_sync.probe(50)
        except Exception:
            pass
        self.clock_model = self.rt_sync.model()
        return self.clock_model

    def send_marker(self, marker: Marker) -> None:
        # The Pro SDK has no marker channel; stamp the label into the next gaze sample's 'marker' column
        # (two markers before the next sample are both kept: "a|b").
        with self._marker_lock:
            self._pending_marker = f"{self._pending_marker}|{marker.label}" if self._pending_marker else marker.label

    def latest_gaze(self):
        g = self._gaze.get()
        return None if g is None else self.norm_to_window(*g)

    # ---------------------------------------------------------------- calibration
    def calibrate(self, session) -> dict[str, Any]:
        if session is None or session.backend is None:
            raise DeviceError("Tobii calibration needs an open window")
        tr = self.tr
        pts = [(float(p[0]), float(p[1])) for p in self.options["calibration_points"]]
        try:
            cal = tr.ScreenBasedCalibration(self.et)
        except Exception as e:
            res = {"result": "failed", "n_points": len(pts), "error": f"this tracker can't do a screen-based calibration ({e})"}
            res["message"] = calibration_verdict(self.id, res)
            return res
        try:
            cal.enter_calibration_mode()
        except Exception as e:
            res = {"result": "failed", "n_points": len(pts),
                   "error": f"could not start calibrating ({_err_name(e)}: {e}); is Eye Tracker Manager or another "
                            "program calibrating this tracker?"}
            res["message"] = calibration_verdict(self.id, res)
            return res
        backend = session.backend
        collected = []
        try:
            for (x, y) in pts:
                px, py = self.norm_to_window(x, y)
                frames = max(1, int(0.8 * backend.refresh_rate))
                for i in range(frames):        # shrinking target: 0.8 s to draw attention, then collect
                    backend.draw_calibration_target(px, py, 20 - 14 * i / frames)
                    backend.flip()
                    if backend.check_escape():
                        res = {"result": "aborted", "n_points": len(pts)}
                        res["message"] = calibration_verdict(self.id, res)
                        return res
                backend.draw_calibration_target(px, py, 6)
                backend.flip()
                status = cal.collect_data(x, y)
                if status != tr.CALIBRATION_STATUS_SUCCESS:
                    status = cal.collect_data(x, y)   # the SDK documentation recommends one retry
                collected.append(status)
            try:
                result = cal.compute_and_apply()
            except Exception as e:
                res = {"result": "failed", "n_points": len(pts), "error": f"{_err_name(e)}: {e}"}
                res["message"] = calibration_verdict(self.id, res)
                return res
        finally:
            try:
                cal.leave_calibration_mode()
            except Exception:
                pass
            try:
                backend.flip()
            except Exception:
                pass
        res = self.summarize_calibration(result, pts)
        res["collect_failures"] = sum(1 for s in collected if s != tr.CALIBRATION_STATUS_SUCCESS)
        self.last_calibration = res
        return res

    def summarize_calibration(self, result: Any, pts: list[tuple[float, float]]) -> dict[str, Any]:
        tr = self.tr
        points, errs = [], []
        for p in result.calibration_points:
            e_px, e_deg, used = [], [], 0
            for s in p.calibration_samples:
                for eye in (s.left_eye, s.right_eye):
                    if eye.validity == tr.VALIDITY_VALID_AND_USED:
                        used += 1
                        a, b = frac_error_to_px_deg(self, eye.position_on_display_area[0] - p.position_on_display_area[0],
                                                    eye.position_on_display_area[1] - p.position_on_display_area[1])
                        e_px.append(a)
                        e_deg.append(b)
            row = {"x": p.position_on_display_area[0], "y": p.position_on_display_area[1], "samples_used": used,
                   "valid": int(used > 0)}
            if e_px:
                row["error_px"] = round(sum(e_px) / len(e_px), 1)
                row["error_deg"] = round(sum(e_deg) / len(e_deg), 3)
                errs.append((row["error_px"], row["error_deg"]))
            points.append(row)
        status = result.status
        res: dict[str, Any] = {"points": points, "n_points": len(pts), "valid_points": sum(p["valid"] for p in points),
                               "tobii_status": status}
        if errs:
            res["mean_error_px"] = round(sum(e[0] for e in errs) / len(errs), 1)
            res["mean_error_deg"] = round(sum(e[1] for e in errs) / len(errs), 3)
        if status == tr.CALIBRATION_STATUS_SUCCESS:
            res["result"] = "poor" if res["valid_points"] < len(pts) or (res.get("mean_error_deg") or 0) > POOR_ERROR_DEG \
                else "ok"
        elif status in (getattr(tr, "CALIBRATION_STATUS_SUCCESS_LEFT_EYE", "-"), getattr(tr, "CALIBRATION_STATUS_SUCCESS_RIGHT_EYE", "-")):
            res["result"] = "partial"
            res["eye"] = "left" if status == getattr(tr, "CALIBRATION_STATUS_SUCCESS_LEFT_EYE", "") else "right"
        else:
            res["result"] = "failed"
        res["message"] = calibration_verdict(self.id, res)
        return res

    def info(self) -> dict[str, Any]:
        out = {"model": self.et.model, "serial": self.et.serial_number, "address": self.et.address,
               "firmware": getattr(self.et, "firmware_version", ""), "frequency": self.srate}
        if getattr(self, "display_area", None):
            out["display_area_mm"] = f"{self.display_area['width_mm']:g}x{self.display_area['height_mm']:g}"
        try:
            out["sdk"] = getattr(self.tr, "__version__", "")
        except Exception:
            pass
        return out
