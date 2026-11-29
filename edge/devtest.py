"""Test one device before a session: does it connect, send data at its rate, see the buttons, take a marker?

``edge test-device study.yaml box`` (or **Test** in the builder's device panel) connects the device the
way a session would, listens for a few seconds and reports:

* connected or not, and why not (with a time limit, so a missing device never hangs the test);
* for every stream: samples received, samples per second against the nominal rate, channels, the
  first values;
* every button press / line change / voice onset of an input device (press the buttons while it runs);
* that a test marker (code 1, label ``edge_test``) was sent to marker-capable devices; when the
  device records a trigger channel, whether the code came back and how long it took;
* the signal quality of every stream (``quality``: per EEG channel RMS, 50/60 Hz line noise, flat or
  saturated, impedance when the amplifier reports it; for eye trackers valid samples and tracking losses).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from .clock import now
from .events import Marker

TRIGGER_CHANNELS = ("TRIG", "trigger", "event", "user", "USER", "marker", "code", "Trigger")
# the simulator that stands in for each real device type (the same as in a session with --simulate-devices)
SIM_MAP = {"tobii": "sim_eyetracker", "gazepoint": "sim_eyetracker", "gtec": "sim_eeg", "mindware": "sim_physio",
           "lsl_inlet": "sim_eeg", "ttl_serial": "ttl_loopback", "parallel_port": "ttl_loopback",
           "lsl_markers": "ttl_loopback", "trigger_adapter": "ttl_loopback", "serial_inputs": "sim_inputs",
           "parallel_inputs": "sim_inputs", "labjack": "sim_inputs", "voice_key": "sim_inputs",
           "camera": "sim_camera"}
SIMULATORS = frozenset(SIM_MAP.values())


def test_device(dtype: str, did: str, options: dict[str, Any] | None = None, seconds: float = 3.0,
                connect_timeout: float = 8.0, marker: bool = True, snapshot_dir: Any = None) -> dict[str, Any]:
    from .devices import create_device
    res: dict[str, Any] = {"device": did, "type": dtype, "connected": False, "streams": {}, "inputs": [],
                           "marker": None, "messages": []}
    try:
        dev = create_device(dtype, did, options or {})
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"
        return res
    ok, why = dev.available()
    if not ok:
        res["error"] = why or "a package this driver needs is not installed"
        return res
    box: dict[str, Any] = {}

    def connect() -> None:
        try:
            dev.connect()
        except Exception as e:
            box["error"] = e

    th = threading.Thread(target=connect, daemon=True)
    th.start()
    th.join(connect_timeout)
    if th.is_alive():
        res["error"] = f"no answer within {connect_timeout:g} s: is it switched on, connected, and the port/address right?"
        return res
    if "error" in box:
        e = box["error"]
        res["error"] = f"{type(e).__name__}: {e}"
        if "port" in str(e).lower():
            try:
                from serial.tools import list_ports
                ports = [f"{p.device} ({p.description})" for p in list_ports.comports()]
            except Exception:
                ports = []
            res["hint"] = ("serial ports on this computer: " + "; ".join(ports)) if ports else \
                "no serial ports found: is the box plugged in, and its driver installed?"
        return res
    res["is_input"] = "input" in dev.capabilities
    res["connected"] = True
    res["info"] = _safe(dev.info)
    if hasattr(dev, "measure_impedance"):      # amplifiers that measure impedance only before recording
        try:
            dev.measure_impedance()
        except Exception:
            pass
    samples: dict[str, list[tuple[float, list[Any]]]] = {s: [] for s in dev.streams}
    dev.add_sink(lambda device, stream, t_dev, t_arr, values: samples.setdefault(stream, []).append((t_arr, list(values))))
    try:
        dev.start()
        t0 = now()
        sent_at = None
        code = 1
        while now() - t0 < seconds:
            dev.poll()
            for ev in dev.drain():
                res["inputs"].append({"input": ev.name, "down": ev.down, "t": round(ev.time - t0, 4)})
            if marker and sent_at is None and now() - t0 > min(1.0, seconds / 3) and "markers" in dev.capabilities \
                    and "video" not in dev.capabilities \
                    and getattr(dev, "takes_markers", True):    # (a camera only puts markers in its video)
                sent_at = now()
                try:
                    dev.send_marker(Marker("edge_test", sent_at, code=code, source="edge.test"))
                    res["marker"] = {"sent": True, "code": code, "label": "edge_test"}
                except Exception as e:
                    res["marker"] = {"sent": False, "error": f"{type(e).__name__}: {e}"}
            time.sleep(0.002)
        dur = now() - t0
        if getattr(dev, "udp", None) is not None:
            dev.udp.wait_idle(0.5)       # MindWare BioLab: did it answer the test event?
        res["info"] = _safe(dev.info) or res["info"]      # now with what the run found out (battery, answers …)
        if "video" in dev.capabilities:       # cameras: a picture, the size and the measured frame rate
            _camera_result(dev, res, snapshot_dir)
        try:
            res["quality"] = dev.quality()
        except Exception as e:
            res["quality"] = {"_error": {"kind": "error", "status": "wait", "reasons": [f"{type(e).__name__}: {e}"]}}
    finally:
        try:
            dev.stop()
        except Exception:
            pass
        try:
            dev.close()
        except Exception:
            pass
    for name, st in dev.streams.items():
        got = samples.get(name, [])
        rate = len(got) / dur if dur > 0 else 0.0
        info = {"samples": len(got), "rate": round(rate, 1), "nominal": st.srate or None, "channels": len(st.channels),
                "first": [_short(v) for v in got[0][1][:8]] if got else None}
        if st.srate and got:
            info["status"] = "ok" if rate >= 0.8 * st.srate else "low"
        elif st.srate:
            info["status"] = "silent"
        else:
            info["status"] = "events"
        tcol = next((st.channels.index(c) for c in TRIGGER_CHANNELS if c in st.channels), None)
        if tcol is not None and res.get("marker", {}) and res["marker"].get("sent") and sent_at is not None:
            back = [t for t, v in got if t >= sent_at - 0.01 and len(v) > tcol
                    and (str(v[tcol]) in ("1", "1.0") or "edge_test" in str(v[tcol]).split("|"))]   # code, or label (Gazepoint USER, Tobii marker)
            info["marker_back"] = {"seen": bool(back), "delay_ms": round((back[0] - sent_at) * 1e3, 2) if back else None}
        res["streams"][name] = info
    res["errors"] = list(dev.errors)
    res["messages"] = _messages(res)
    return res


def _camera_result(dev: Any, res: dict[str, Any], snapshot_dir: Any) -> None:
    import base64
    try:
        info = dev.info()
        res["camera"] = {k: info.get(k) for k in ("width", "height", "fps_requested", "fps_measured", "dropped",
                                                    "backend", "simulated") if k in info}
        res["camera"]["frames"] = getattr(dev, "frames_live", None)
        png = dev.snapshot_png()
    except Exception as e:
        res["camera_error"] = f"camera snapshot: {type(e).__name__}: {e}"
        return
    if not png:
        return
    res["snapshot_png"] = base64.b64encode(png).decode("ascii")
    if snapshot_dir is not None:
        try:
            from .data import safe_filename
            p = Path(snapshot_dir) / f"{safe_filename(res['device'])}_snapshot.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(png)
            res["snapshot"] = str(p)
        except OSError as e:
            res["camera_error"] = f"the snapshot could not be saved: {e}"


def _messages(res: dict[str, Any]) -> list[str]:
    info = {"camera":(res.get("info") or {}).get("backend") or "?"} if res.get("camera") else res.get("info")
    out = [f"connected{(' — ' + ', '.join(f'{k}: {v}' for k, v in info.items())) if info else ''}"]
    c = res.get("camera")
    if c:
        fps, want = c.get("fps_measured"), c.get("fps_requested")
        line = (f"camera: {c.get('width')}×{c.get('height')}, " + (f"{fps:g} frames/s" if fps else "no frame rate yet")
                + (f" (asked for {want:g})" if want else "") + f", {c.get('dropped') or 0} dropped")
        if fps and want and fps < 0.8 * want:
            line += (f": only {fps:g} of {want:g} frames/s (too little light, a busy USB hub, or a picture size the "
                     "camera can't deliver at that rate)")
        out.append(line)
        if res.get("snapshot"):
            out.append(f"a snapshot is saved: {res['snapshot']}")
    for name, s in res["streams"].items():
        if s["status"] == "silent":
            out.append(f"stream {name}: no data at all (nominal {s['nominal']:g}/s): is the device recording / streaming?")
        elif s["status"] == "low":
            out.append(f"stream {name}: only {s['rate']}/s, expected {s['nominal']:g}/s")
        elif s["status"] == "ok":
            out.append(f"stream {name}: {s['rate']}/s (nominal {s['nominal']:g}), {s['channels']} channels")
        if s.get("marker_back"):
            mb = s["marker_back"]
            out.append(f"stream {name}: the test marker came back after {mb['delay_ms']} ms" if mb["seen"]
                       else f"stream {name}: the test marker did not appear in its trigger channel")
    from .quality import summary_words
    for name, q in (res.get("quality") or {}).items():
        if q.get("status") not in (None, "wait") and q.get("kind") in ("signal", "gaze"):
            out.append(f"signal quality {name}: {summary_words(q)}")
    if res["inputs"]:
        names = sorted({i["input"] for i in res["inputs"] if i["down"]})
        out.append(f"inputs seen: {', '.join(names) or '(releases only)'}")
    elif res.get("is_input"):
        out.append("no inputs during the test: press the buttons (or speak) while it runs")
    udp = (res.get("info") or {}).get("udp") if isinstance(res.get("info"), dict) else None
    if isinstance(udp, dict) and udp.get("sent"):
        rtt = f" (round trip {udp['round_trip_ms_median']} ms)" if udp.get("round_trip_ms_median") is not None else ""
        out.append(f"BioLab answered {udp.get('ok', 0)} of {udp['sent']} UDP command(s) OK{rtt}"
                   + (f", refused {udp['errors']}: is it acquiring?" if udp.get("errors") else ""))
    m = res.get("marker")
    if m:
        out.append(f"test marker {'sent (code 1, label edge_test): check it arrived in the recording' if m.get('sent') else 'failed: ' + m.get('error', '')}")
    return out


def _short(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 4) if v == v and abs(v) != float("inf") else None   # NaN (eyes lost) isn't valid JSON
    return v if isinstance(v, (int, str, bool)) or v is None else str(v)


def _safe(fn) -> Any:
    try:
        return fn() or {}
    except Exception:
        return {}


def test_experiment_device(exp, did: str, seconds: float = 3.0, simulate: bool = False) -> dict[str, Any]:
    spec = next((d for d in exp.devices if d.id == did), None)
    if spec is None:
        raise ValueError(f"no device '{did}' in this experiment ({', '.join(d.id for d in exp.devices) or 'none'})")
    dtype, options = spec.type, dict(spec.options)
    note = None
    if simulate and dtype in SIM_MAP:
        sim = SIM_MAP[dtype]
        from .devices import device_registry
        keep = device_registry()[sim].options_schema
        note = f"SIMULATED: EDGE's '{sim}' stood in for the {dtype}; this says nothing about the real device"
        dtype, options = sim, {k: v for k, v in options.items() if k in keep}
    elif dtype in SIMULATORS:
        note = f"SIMULATED: '{dtype}' is EDGE's simulator in the experiment itself, not real hardware"
    snap = None
    from .devices import device_registry
    if "video" in getattr(device_registry().get(dtype), "capabilities", ()):
        snap = Path(exp.base_dir) / str((exp.settings.get("data") or {}).get("dir") or "data") / "device_tests"
    res = test_device(dtype, did, options, seconds=seconds, snapshot_dir=snap)
    if note:
        res["simulated"] = dtype
        res["messages"] = [note] + list(res.get("messages") or [])
        if not res.get("connected") and res.get("error"):
            res["error"] = f"{res['error']} (simulated {dtype})"
    return res
