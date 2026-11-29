"""Shared helpers of the screen-based eye-tracker drivers (Tobii Pro, Gazepoint).

* :func:`screen_geometry`  the window size in px and the monitor's width and viewing distance (cm), from the
  experiment settings, to turn calibration errors in screen fractions into px and degrees of visual angle;
* :func:`calibration_verdict`  one plain sentence for the researcher about a calibration result;
* :class:`GazeHold`  the latest valid gaze position, forgotten after ``hold`` seconds so gaze-contingent items
  never react to a stale position (tracking lost, tracker unplugged).
"""

from __future__ import annotations

import math
import time
from typing import Any

# A calibration whose mean error is above these is reported as "poor" (Tobii Pro and Gazepoint specify
# about 0.3-1 degree for a good calibration; 1.5-2 degrees is where gaze-contingent areas start to miss).
POOR_ERROR_DEG = 1.5


def screen_geometry(dev: Any) -> dict[str, float]:
    w, h = dev.window_size()
    mon: dict[str, Any] = {}
    sess = getattr(dev, "session", None)
    try:
        win = (sess.settings or {}).get("window") or {} if sess is not None else {}
        mon = win.get("monitor") or {} if isinstance(win.get("monitor"), dict) else {}
    except Exception:
        mon = {}
    return {"width_px": float(w), "height_px": float(h), "width_cm": float(mon.get("width_cm") or 53.0),
            "distance_cm": float(mon.get("distance_cm") or 60.0), "known": bool(mon.get("width_cm"))}


def frac_error_to_px_deg(dev: Any, dx: float, dy: float) -> tuple[float, float]:
    """An error given as screen fractions (dx, dy) in px and in degrees of visual angle (at the screen centre)."""
    g = screen_geometry(dev)
    px = math.hypot(dx * g["width_px"], dy * g["height_px"])
    cm = px * g["width_cm"] / g["width_px"]
    return px, math.degrees(math.atan2(cm, g["distance_cm"]))


def calibration_verdict(device_id: str, res: dict[str, Any]) -> str:
    """'eyetracker calibration: poor (7 of 9 points, mean error 1.9°): ...' for the log and session.json."""
    r = res.get("result")
    bits = []
    if res.get("valid_points") is not None and res.get("n_points"):
        bits.append(f"{res['valid_points']} of {res['n_points']} points")
    if res.get("mean_error_deg") is not None:
        bits.append(f"mean error {res['mean_error_deg']:.2f}°")
    elif res.get("mean_error_px") is not None:
        bits.append(f"mean error {res['mean_error_px']:.0f} px")
    detail = f" ({', '.join(bits)})" if bits else ""
    advice = {
        "ok": "",
        "poor": ": recalibrate before relying on gaze positions (check the participant's position and the lighting)",
        "partial": ": only one eye calibrated; recalibrate, or record that eye only",
        "failed": ": no usable calibration; check that the eyes are tracked (position, glasses, lighting) and run it again",
        "aborted": ": stopped before the end; gaze data uses the previous (or default) calibration",
        "timeout_or_aborted": ": no result came back; gaze data uses the previous (or default) calibration",
    }.get(str(r), "")
    why = f" — {res['error']}" if res.get("error") else ""
    return f"{device_id} calibration: {r}{detail}{advice}{why}"


def check_window(dev: Any) -> None:
    """Screen-based trackers report gaze as a fraction of the whole screen: a window that doesn't fill the screen
    puts every gaze position (gaze areas, gaze_follow, AOIs) in the wrong place. Say so when a real session opens
    such a window (not in test runs, which have no screen)."""
    sess = getattr(dev, "session", None)
    be = getattr(sess, "backend", None)
    if sess is None or be is None or getattr(be, "name", "") in ("headless", "browser"):
        return
    win = (getattr(sess, "settings", None) or {}).get("window") or {}
    if isinstance(win, dict) and not win.get("fullscreen"):
        msg = (f"{dev.id}: the eye tracker reports where people look on the whole screen, but the experiment runs in "
               "a window, so gaze positions only match the window if it fills the screen: set Full screen "
               "(settings.window.fullscreen: true)")
        try:
            sess.log(f"[edge] WARNING {msg}")
            sess.warnings.append(msg)
        except Exception:
            pass


class GazeHold:
    """Latest valid gaze in normalized screen coordinates, with its arrival time; ``get`` forgets it after ``hold`` s."""

    def __init__(self, hold: float = 0.15):
        self.hold = float(hold)
        self._xy: tuple[float, float] | None = None
        self._t = 0.0

    def set(self, x: float, y: float) -> None:
        self._xy = (x, y)          # one tuple assignment: safe to read from another thread
        self._t = time.monotonic()

    def get(self) -> tuple[float, float] | None:
        xy = self._xy
        if xy is None or (self.hold > 0 and time.monotonic() - self._t > self.hold):
            return None
        return xy
