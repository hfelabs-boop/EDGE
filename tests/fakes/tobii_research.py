"""A stand-in for the Tobii Pro SDK's ``tobii_research`` module (SDK 2.1), for tests without a tracker.

Same names, values and shapes as the real module (checked against the SDK 2.1 Python reference on
developer.tobiipro.com and the Python layer of the tobii-research 2.1.0 wheel):

* ``find_all_eyetrackers()`` → tuple of ``EyeTracker``; ``EyeTracker(address)`` raises
  ``EyeTrackerConnectionFailedError`` for an unknown address; properties address, model, device_name,
  serial_number, firmware_version, runtime_version, device_capabilities;
* ``get_system_time_stamp()`` → int microseconds on this computer's clock;
* ``subscribe_to(EYETRACKER_GAZE_DATA, callback, as_dictionary=True)``: the callback gets, on the SDK's own
  thread, dicts with the keys of ``GazeData`` — ``device_time_stamp``, ``system_time_stamp`` (int µs),
  ``left_/right_gaze_point_on_display_area`` (2-tuple, normalized, (0, 0) top left),
  ``..._gaze_point_in_user_coordinate_system`` (3-tuple mm), ``..._gaze_point_validity`` (int 0/1),
  ``..._pupil_diameter`` (float mm), ``..._pupil_validity``, ``..._gaze_origin_in_user_coordinate_system``,
  ``..._gaze_origin_validity``; invalid values are NaN. Samples come in small bursts, like the SDK's pump;
  subscribing twice with the same callback raises ``EyeTrackerInvalidOperationError``;
* notifications (CONNECTION_LOST / RESTORED, STREAM_BUFFER_OVERFLOW) as dicts with ``system_time_stamp``;
  ``EYETRACKER_TIME_SYNCHRONIZATION_DATA`` dicts (system_request_time_stamp, device_time_stamp,
  system_response_time_stamp); ``EYETRACKER_EXTERNAL_SIGNAL`` dicts (value, change_type, device_time_stamp,
  system_time_stamp) with the initial value on subscribing;
* ``ScreenBasedCalibration``: enter/leave_calibration_mode, collect_data(x, y) → CALIBRATION_STATUS_*,
  compute_and_apply() → CalibrationResult(status, calibration_points) — on failure the points are an empty
  tuple, as in the SDK; samples' validity is VALIDITY_VALID_AND_USED / VALID_BUT_NOT_USED / INVALID_AND_NOT_USED;
* ``apply_licenses`` → tuple of FailedLicense (validation_result strings).

Simulation controls (not in the real SDK) live in ``SIM``: the trackers present, the participant's gaze
(``SIM.look_at``), calibration quality, the device clock's drift, ``SIM.disconnect()`` / ``SIM.reconnect()``.
``EDGE_FAKE_TOBII`` (JSON) configures it in a subprocess, e.g. ``{"model": "Tobii Pro Spark", "frequency": 60}``.
"""

from __future__ import annotations

import json
import math
import os
import random
import threading
import time
from typing import Any

__version__ = "2.1.0 (EDGE test fake)"

# ---------------------------------------------------------------- constants (values as in SDK 2.1)
CALIBRATION_STATUS_FAILURE = "calibration_status_failure"
CALIBRATION_STATUS_SUCCESS = "calibration_status_success"
CALIBRATION_STATUS_SUCCESS_LEFT_EYE = "calibration_status_success_left_eye"
CALIBRATION_STATUS_SUCCESS_RIGHT_EYE = "calibration_status_success_right_eye"
VALIDITY_INVALID_AND_NOT_USED = "validity_invalid_and_not_used"
VALIDITY_VALID_BUT_NOT_USED = "validity_valid_but_not_used"
VALIDITY_VALID_AND_USED = "validity_valid_and_used"
EXTERNAL_SIGNAL_CHANGE_TYPE_VALUE_CHANGED = "external_signal_change_type_value_changed"
EXTERNAL_SIGNAL_CHANGE_TYPE_INITIAL_VALUE = "external_signal_change_type_initial_value"
EXTERNAL_SIGNAL_CHANGE_TYPE_CONNECTION_RESTORED = "external_signal_change_type_connection_restored"
CAPABILITY_CAN_SET_DISPLAY_AREA = "capability_can_set_display_area"
CAPABILITY_HAS_EXTERNAL_SIGNAL = "capability_has_external_signal"
CAPABILITY_HAS_EYE_IMAGES = "capability_has_eye_images"
CAPABILITY_HAS_GAZE_DATA = "capability_has_gaze_data"
CAPABILITY_CAN_DO_SCREEN_BASED_CALIBRATION = "capability_can_do_screen_based_calibration"
CAPABILITY_CAN_DO_MONOCULAR_CALIBRATION = "capability_can_do_monocular_calibration"
CAPABILITY_HAS_EYE_OPENNESS_DATA = "capability_has_eye_openness_data"
EYETRACKER_EXTERNAL_SIGNAL = "eyetracker_external_signal"
EYETRACKER_EYE_IMAGES = "eyetracker_eye_images"
EYETRACKER_GAZE_DATA = "eyetracker_gaze_data"
EYETRACKER_USER_POSITION_GUIDE = "eyetracker_user_position_guide"
EYETRACKER_NOTIFICATION_CALIBRATION_MODE_ENTERED = "eyetracker_notification_calibration_mode_entered"
EYETRACKER_NOTIFICATION_CALIBRATION_MODE_LEFT = "eyetracker_notification_calibration_mode_left"
EYETRACKER_NOTIFICATION_CALIBRATION_CHANGED = "eyetracker_notification_calibration_changed"
EYETRACKER_NOTIFICATION_CONNECTION_LOST = "eyetracker_notification_connection_lost"
EYETRACKER_NOTIFICATION_CONNECTION_RESTORED = "eyetracker_notification_connection_restored"
EYETRACKER_NOTIFICATION_DISPLAY_AREA_CHANGED = "eyetracker_notification_display_area_changed"
EYETRACKER_NOTIFICATION_GAZE_OUTPUT_FREQUENCY_CHANGED = "eyetracker_notification_gaze_output_frequency_changed"
EYETRACKER_NOTIFICATION_EYE_TRACKING_MODE_CHANGED = "eyetracker_notification_eye_tracking_mode_changed"
EYETRACKER_NOTIFICATION_DEVICE_FAULTS = "eyetracker_notification_device_faults"
EYETRACKER_NOTIFICATION_DEVICE_WARNINGS = "eyetracker_notification_device_warnings"
EYETRACKER_NOTIFICATION_STREAM_BUFFER_OVERFLOW = "eyetracker_notification_stream_buffer_overflow"
EYETRACKER_STREAM_ERRORS = "eyetracker_stream_errors"
EYETRACKER_TIME_SYNCHRONIZATION_DATA = "eyetracker_time_synchronization_data"
EYETRACKER_EYE_OPENNESS_DATA = "eyetracker_eye_openness_data"
LICENSE_TAMPERED = "license_tampered"
LICENSE_INVALID_APPLICATION_SIGNATURE = "license_invalid_application_signature"
LICENSE_NONSIGNED_APPLICATION = "license_nonsigned_application"
LICENSE_EXPIRED = "license_expired"
LICENSE_PREMATURE = "license_premature"
LICENSE_INVALID_PROCESS_NAME = "license_invalid_process_name"
LICENSE_INVALID_SERIAL_NUMBER = "license_invalid_serial_number"
LICENSE_INVALID_MODEL = "license_invalid_model"
LICENSE_UNKNOWN_ERROR = "license_unknown_error"

_NOTIFICATIONS = {EYETRACKER_NOTIFICATION_CALIBRATION_MODE_ENTERED, EYETRACKER_NOTIFICATION_CALIBRATION_MODE_LEFT,
                  EYETRACKER_NOTIFICATION_CALIBRATION_CHANGED, EYETRACKER_NOTIFICATION_CONNECTION_LOST,
                  EYETRACKER_NOTIFICATION_CONNECTION_RESTORED, EYETRACKER_NOTIFICATION_DISPLAY_AREA_CHANGED,
                  EYETRACKER_NOTIFICATION_GAZE_OUTPUT_FREQUENCY_CHANGED,
                  EYETRACKER_NOTIFICATION_EYE_TRACKING_MODE_CHANGED, EYETRACKER_NOTIFICATION_DEVICE_FAULTS,
                  EYETRACKER_NOTIFICATION_DEVICE_WARNINGS, EYETRACKER_NOTIFICATION_STREAM_BUFFER_OVERFLOW}
_STREAMS = {EYETRACKER_GAZE_DATA, EYETRACKER_EXTERNAL_SIGNAL, EYETRACKER_TIME_SYNCHRONIZATION_DATA,
            EYETRACKER_STREAM_ERRORS, EYETRACKER_EYE_IMAGES, EYETRACKER_USER_POSITION_GUIDE,
            EYETRACKER_EYE_OPENNESS_DATA}


# ---------------------------------------------------------------- errors (names as in the SDK)
class EyeTrackerConnectionFailedError(Exception):
    pass


class EyeTrackerFeatureNotSupportedError(Exception):
    pass


class EyeTrackerInternalError(Exception):
    pass


class EyeTrackerInvalidOperationError(Exception):
    pass


class EyeTrackerLicenseError(Exception):
    pass


class EyeTrackerOperationFailedError(Exception):
    pass


class EyeTrackerUnavailableError(Exception):
    pass


class EyeTrackerDisplayAreaNotValidError(Exception):
    pass


# ---------------------------------------------------------------- licenses, display area
class LicenseKey:
    def __init__(self, key_string: bytes):
        self.key_string = key_string


class FailedLicense:
    def __init__(self, key_string: bytes, validation_result: str):
        self.key_string = key_string
        self.validation_result = validation_result


class DisplayArea:
    def __init__(self, d: dict[str, Any]):
        self.top_left = tuple(d["top_left"])
        self.top_right = tuple(d["top_right"])
        self.bottom_left = tuple(d["bottom_left"])
        self.bottom_right = tuple(d.get("bottom_right") or (self.top_right[0], self.bottom_left[1], self.bottom_left[2]))
        self.width = math.dist(self.top_left, self.top_right)
        self.height = math.dist(self.top_left, self.bottom_left)


# ---------------------------------------------------------------- calibration result objects
class CalibrationEyeData:
    def __init__(self, position_on_display_area: tuple[float, float], validity: str):
        self.position_on_display_area = position_on_display_area
        self.validity = validity


class CalibrationSample:
    def __init__(self, left_eye: CalibrationEyeData, right_eye: CalibrationEyeData):
        self.left_eye = left_eye
        self.right_eye = right_eye


class CalibrationPoint:
    def __init__(self, position_on_display_area: tuple[float, float], calibration_samples: tuple):
        self.position_on_display_area = position_on_display_area
        self.calibration_samples = calibration_samples


class CalibrationResult:
    def __init__(self, status: str, calibration_points: tuple):
        self.status = status
        self.calibration_points = calibration_points


# ---------------------------------------------------------------- the simulation
MODELS = {"Tobii Pro Spectrum": (60.0, 120.0, 150.0, 300.0, 600.0, 1200.0),
          "Tobii Pro Fusion": (60.0, 120.0, 250.0),
          "Tobii Pro Spark": (60.0,),
          "Tobii Pro Nano": (60.0,)}


class _Sim:
    def __init__(self):
        self.reset()

    def reset(self, **cfg: Any) -> None:
        env = {}
        try:
            env = json.loads(os.environ.get("EDGE_FAKE_TOBII") or "{}")
        except ValueError:
            env = {}
        cfg = {**env, **cfg}
        self.model = cfg.get("model", "Tobii Pro Spectrum")
        self.serial = cfg.get("serial", "TPSP1-010109144931")
        self.present = bool(cfg.get("present", True))
        self.frequency = float(cfg.get("frequency", MODELS.get(self.model, (60.0,))[0]))
        self.calibration = cfg.get("calibration", "good")      # good | poor | fail | left_only | busy
        self.license_needed = bool(cfg.get("license_needed", False))
        self.drift_ppm = float(cfg.get("drift_ppm", 0.0))     # system clock vs this computer's real clock
        self.latency_us = int(cfg.get("latency_us", 3000))
        self.look_at = tuple(cfg.get("look_at", (0.5, 0.5)))
        self.blinks = bool(cfg.get("blinks", True))
        self.tracking = bool(cfg.get("tracking", True))      # False: nobody in front of the tracker
        self.seed = int(cfg.get("seed", 1))
        self.connected = True
        self.trackers: list[EyeTracker] = []
        self._t0 = time.monotonic()
        self.sys_offset_us = 7_000_000_000                    # the system clock has its own epoch

    # this computer's clock as the SDK reads it ("system time stamp", microseconds)
    def system_us(self) -> int:
        return self.sys_offset_us + int((time.monotonic() - self._t0) * (1 + self.drift_ppm * 1e-6) * 1e6)

    def device_us(self, system_us: int) -> int:
        return 123_456_789 + int((system_us - self.sys_offset_us) * (1 - 15e-6))   # the tracker's own clock

    def disconnect(self) -> None:
        self.connected = False
        for et in self.trackers:
            et._notify(EYETRACKER_NOTIFICATION_CONNECTION_LOST, {"system_time_stamp": self.system_us()})

    def reconnect(self) -> None:
        self.connected = True
        for et in self.trackers:
            et._notify(EYETRACKER_NOTIFICATION_CONNECTION_RESTORED, {"system_time_stamp": self.system_us()})

    def pulse(self, value: int) -> None:
        for et in self.trackers:
            et._external(value, EXTERNAL_SIGNAL_CHANGE_TYPE_VALUE_CHANGED)


SIM = _Sim()


def get_system_time_stamp() -> int:
    return SIM.system_us()


def find_all_eyetrackers() -> tuple:
    if not SIM.present:
        return ()
    return (EyeTracker(f"tobii-prp://{SIM.serial}"),)


class EyeTracker:
    def __init__(self, address: str):
        if not isinstance(address, str) or not address:
            raise ValueError("An EyeTracker must be initialized with a URI.")
        if not SIM.present or address != f"tobii-prp://{SIM.serial}":
            raise EyeTrackerConnectionFailedError(f"connection to {address} failed")
        self.__address = address
        self.__subs: dict[str, dict[Any, bool]] = {}
        self.__lock = threading.Lock()
        self.__pump: threading.Thread | None = None
        self.__stop = threading.Event()
        self.__ext_value = 255
        self.__licensed = not SIM.license_needed
        SIM.trackers.append(self)

    # properties as in the SDK
    address = property(lambda self: self.__address)
    model = property(lambda self: SIM.model)
    device_name = property(lambda self: "")
    serial_number = property(lambda self: SIM.serial)
    firmware_version = property(lambda self: "2.6.1-ts-1")
    runtime_version = property(lambda self: "2.1.0")

    @property
    def device_capabilities(self) -> tuple:
        caps = [CAPABILITY_HAS_GAZE_DATA, CAPABILITY_CAN_DO_SCREEN_BASED_CALIBRATION, CAPABILITY_CAN_SET_DISPLAY_AREA]
        if SIM.model in ("Tobii Pro Spectrum", "Tobii Pro Fusion"):
            caps.append(CAPABILITY_HAS_EXTERNAL_SIGNAL)
        return tuple(caps)

    def apply_licenses(self, license_key_ring: Any) -> tuple:
        keys = license_key_ring if isinstance(license_key_ring, (list, tuple)) else [license_key_ring]
        failed = []
        for k in keys:
            raw = k if isinstance(k, bytes) else k.key_string
            if raw.strip() == b"VALID-" + SIM.serial.encode():
                self.__licensed = True
            else:
                failed.append(FailedLicense(raw, LICENSE_INVALID_SERIAL_NUMBER))
        return tuple(failed)

    def clear_applied_licenses(self) -> None:
        self.__licensed = not SIM.license_needed

    def get_all_gaze_output_frequencies(self) -> tuple:
        return MODELS.get(SIM.model, (60.0,))

    def get_gaze_output_frequency(self) -> float:
        return SIM.frequency

    def set_gaze_output_frequency(self, gaze_output_frequency: float) -> None:
        f = float(gaze_output_frequency)
        if f not in self.get_all_gaze_output_frequencies():
            raise ValueError(f"{f} is not a valid gaze output frequency")
        SIM.frequency = f

    def get_display_area(self) -> DisplayArea:
        return DisplayArea({"top_left": (-265.0, 330.0, 50.0), "top_right": (265.0, 330.0, 50.0),
                            "bottom_left": (-265.0, 32.0, 10.0)})

    # subscriptions
    def subscribe_to(self, subscription_type: str, callback: Any, as_dictionary: bool = False) -> None:
        if subscription_type not in _STREAMS | _NOTIFICATIONS:
            raise EyeTrackerInvalidOperationError("invalid parameter")
        with self.__lock:
            subs = self.__subs.setdefault(subscription_type, {})
            if callback in subs:
                raise EyeTrackerInvalidOperationError("already subscribed with this callback")
            if subscription_type == EYETRACKER_GAZE_DATA and not self.__licensed:
                del self.__subs[subscription_type]
                raise EyeTrackerLicenseError("insufficient license level")
            subs[callback] = as_dictionary
        if subscription_type == EYETRACKER_EXTERNAL_SIGNAL:
            self._external(self.__ext_value, EXTERNAL_SIGNAL_CHANGE_TYPE_INITIAL_VALUE)
        if subscription_type in (EYETRACKER_GAZE_DATA, EYETRACKER_TIME_SYNCHRONIZATION_DATA) and self.__pump is None:
            self.__stop.clear()
            self.__pump = threading.Thread(target=self._pump_loop, daemon=True, name="tobii-fake-pump")
            self.__pump.start()

    def unsubscribe_from(self, subscription_type: str, callback: Any = None) -> None:
        with self.__lock:
            subs = self.__subs.get(subscription_type)
            if subs is not None:
                if callback in subs:
                    del subs[callback]
                if callback is None or not subs:
                    del self.__subs[subscription_type]
            running = any(k in self.__subs for k in (EYETRACKER_GAZE_DATA, EYETRACKER_TIME_SYNCHRONIZATION_DATA))
        if not running and self.__pump is not None:
            self.__stop.set()
            self.__pump.join(1.0)
            self.__pump = None

    def _deliver(self, kind: str, data: dict[str, Any]) -> None:
        with self.__lock:
            cbs = list((self.__subs.get(kind) or {}).items())
        for cb, as_dict in cbs:
            try:
                cb(dict(data) if as_dict else _Obj(data))
            except Exception as e:                       # the SDK reports callback errors as stream errors
                errs = list((self.__subs.get(EYETRACKER_STREAM_ERRORS) or {}).items())
                for ecb, _ in errs:
                    ecb({"system_time_stamp": SIM.system_us(), "source": "user", "error": "user_error",
                         "message": f"{type(e).__name__}: {e}"})

    def _notify(self, kind: str, data: dict[str, Any]) -> None:
        self._deliver(kind, {**data, "notification_type": kind})

    def _external(self, value: int, change: str) -> None:
        self.__ext_value = value
        s = SIM.system_us()
        self._deliver(EYETRACKER_EXTERNAL_SIGNAL, {"value": value, "change_type": change,
                                                   "device_time_stamp": SIM.device_us(s), "system_time_stamp": s})

    def _pump_loop(self) -> None:
        rng = random.Random(SIM.seed)
        period_us = 1e6 / SIM.frequency
        next_us = float(SIM.system_us())
        last_sync = 0.0
        while not self.__stop.is_set():
            time.sleep(0.004)                  # the SDK delivers what arrived since the last wake-up
            now = SIM.system_us()
            if not SIM.connected:
                next_us = float(now)
                continue
            while next_us + SIM.latency_us <= now:
                self._deliver(EYETRACKER_GAZE_DATA, _gaze_sample(int(next_us), rng))
                next_us += period_us
            if time.monotonic() - last_sync > 0.5:
                last_sync = time.monotonic()
                req = SIM.system_us()
                resp = req + rng.randint(80, 400)
                self._deliver(EYETRACKER_TIME_SYNCHRONIZATION_DATA,
                              {"system_request_time_stamp": req, "device_time_stamp": SIM.device_us((req + resp) // 2),
                               "system_response_time_stamp": resp})


class _Obj:
    def __init__(self, d: dict[str, Any]):
        self.__dict__.update(d)


def _gaze_sample(sys_us: int, rng: random.Random) -> dict[str, Any]:
    t = (sys_us - SIM.sys_offset_us) / 1e6
    blink = (SIM.blinks and (t % 3.0) > 2.85) or not SIM.tracking
    nan = float("nan")
    d: dict[str, Any] = {"device_time_stamp": SIM.device_us(sys_us), "system_time_stamp": sys_us}
    for eye, dx in (("left", -0.004), ("right", 0.004)):
        if blink:
            d[f"{eye}_gaze_point_on_display_area"] = (nan, nan)
            d[f"{eye}_gaze_point_in_user_coordinate_system"] = (nan, nan, nan)
            d[f"{eye}_gaze_point_validity"] = 0
            d[f"{eye}_pupil_diameter"] = nan
            d[f"{eye}_pupil_validity"] = 0
            d[f"{eye}_gaze_origin_in_user_coordinate_system"] = (nan, nan, nan)
            d[f"{eye}_gaze_origin_validity"] = 0
            continue
        x = SIM.look_at[0] + dx + rng.gauss(0, 0.003)
        y = SIM.look_at[1] + rng.gauss(0, 0.003)
        d[f"{eye}_gaze_point_on_display_area"] = (x, y)
        d[f"{eye}_gaze_point_in_user_coordinate_system"] = (-265 + 530 * x, 330 - 298 * y, 50 - 40 * y)
        d[f"{eye}_gaze_point_validity"] = 1
        d[f"{eye}_pupil_diameter"] = 3.2 + 0.2 * math.sin(t) + rng.gauss(0, 0.02)
        d[f"{eye}_pupil_validity"] = 1
        d[f"{eye}_gaze_origin_in_user_coordinate_system"] = (30.0 * (1 if eye == "right" else -1), 150.0, 620.0)
        d[f"{eye}_gaze_origin_validity"] = 1
    return d


class ScreenBasedCalibration:
    def __init__(self, eyetracker: EyeTracker):
        if not isinstance(eyetracker, EyeTracker):
            raise ValueError("A ScreenBasedCalibration object must be initialized with an EyeTracker.")
        if CAPABILITY_CAN_DO_SCREEN_BASED_CALIBRATION not in eyetracker.device_capabilities:
            raise ValueError("A ScreenBasedCalibration object must be initialized with an EyeTracker that supports "
                             "screen based calibration.")
        self._et = eyetracker
        self._in = False
        self._data: dict[tuple[float, float], list[CalibrationSample]] = {}
        self._rng = random.Random(SIM.seed + 1)

    def enter_calibration_mode(self) -> None:
        if SIM.calibration == "busy":
            raise EyeTrackerInvalidOperationError("another client is calibrating")
        if self._in:
            raise EyeTrackerInvalidOperationError("already in calibration mode")
        self._in = True

    def leave_calibration_mode(self) -> None:
        if not self._in:
            raise EyeTrackerInvalidOperationError("not in calibration mode")
        self._in = False

    def collect_data(self, x: float, y: float) -> str:
        if not self._in:
            raise EyeTrackerInvalidOperationError("not in calibration mode")
        x, y = float(x), float(y)
        q = SIM.calibration
        if q == "fail":
            return CALIBRATION_STATUS_FAILURE
        err = 0.004 if q in ("good", "left_only") else 0.05
        samples = []
        for _ in range(10):
            def eye(ok: bool) -> CalibrationEyeData:
                if not ok:
                    return CalibrationEyeData((float("nan"), float("nan")), VALIDITY_INVALID_AND_NOT_USED)
                return CalibrationEyeData((x + self._rng.uniform(-err, err), y + self._rng.uniform(-err, err)),
                                          VALIDITY_VALID_AND_USED)
            bad_point = q == "poor" and (x, y) == (0.9, 0.9)
            samples.append(CalibrationSample(eye(not bad_point), eye(q != "left_only" and not bad_point)))
        self._data[(x, y)] = samples
        return CALIBRATION_STATUS_SUCCESS

    def discard_data(self, x: float, y: float) -> None:
        self._data.pop((float(x), float(y)), None)

    def compute_and_apply(self) -> CalibrationResult:
        if not self._in:
            raise EyeTrackerInvalidOperationError("not in calibration mode")
        if SIM.calibration == "fail" or not self._data:
            return CalibrationResult(CALIBRATION_STATUS_FAILURE, ())
        if SIM.calibration == "left_only":
            return CalibrationResult(CALIBRATION_STATUS_SUCCESS_LEFT_EYE, ())
        return CalibrationResult(CALIBRATION_STATUS_SUCCESS,
                                 tuple(CalibrationPoint(p, tuple(s)) for p, s in self._data.items()))
