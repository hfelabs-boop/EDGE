"""What the builder's Add device dialog offers (Build › Devices › Add device), in groups.

One list, made here so the dialog, the Kind drop-down and the tests agree: every device kind the registry knows is
offered once at least, except those whose feature is turned off (``edge/features.py``, e.g. Cameras). Simulated kinds
are for testing: ``expert`` marks them, and the builder lists them in Expert mode (search finds them in Simple mode too).
"""

from __future__ import annotations

from typing import Any

from .. import features
from . import device_registry

# (group, [(type, label, options, {id_hint, desc, keywords})])
GROUPS: list[tuple[str, list[tuple]]] = [
    ("Eye tracker", [
        ("tobii", "Tobii Pro eye tracker"), ("gazepoint", "Gazepoint eye tracker"),
        ("lsl_inlet", "Any eye tracker on LSL", {"stream_type": "Gaze"})]),
    ("EEG / physiology", [
        ("gtec", "g.tec Unicorn", {"mode": "unicorn", "channel_names": ["standard"]}, {"id_hint": "eeg",
         "desc": "Unicorn Hybrid Black over Bluetooth: 8 EEG channels at 250 Hz (sites Fz C3 Cz C4 Pz PO7 Oz PO8), motion "
                 "and battery. Needs the Unicorn Suite's Python API (UnicornPy) and the headset paired in Windows Bluetooth "
                 "settings. Event times come from EDGE's clock: the Unicorn has no trigger input."}),
        ("gtec", "g.tec g.USBamp / g.HIamp / g.Nautilus (g.NEEDaccess)",
         {"mode": "gds", "impedance_at_start": True, "trigger_input": True, "trigger": "serial"}, {"id_hint": "eeg",
         "desc": "Through g.NEEDaccess (pygds, installed with it; not the pygds on PyPI). Measures impedances before "
                 "recording, records the digital inputs, and sends each marker's code into them through a USB trigger "
                 "box: set its port."}),
        ("gtec", "g.tec amplifier via LSL (Unicorn LSL, g.NEEDaccess LSL)", {"mode": "lsl"}, {"id_hint": "eeg",
         "desc": "Records the stream of a g.tec LSL app. Unicorn LSL streams are recognised and their channels named."}),
        ("mindware", "MindWare BioLab (markers via trigger box)", {"trigger": "serial", "pulse_ms": 10, "srate": 500},
         {"id_hint": "physio",
          "desc": "Event codes 1–255 into the BioNex Digital I/O, sample-exact. In BioLab: Configuration > Events > "
                  "Synchronous Events, Event Mode Summary; set srate to BioLab's sample rate. Writes mindware_events.txt "
                  "for the HRV, EDA and IMP apps."}),
        ("mindware", "MindWare BioLab (network events, UDP)", {"trigger": "udp", "host": "127.0.0.1", "udp_start": True},
         {"id_hint": "physio",
          "desc": "Events over the network to BioLab 3.3+ (UDP port 1776), a few ms late. In BioLab: Configuration > "
                  "Events > Network Events, UDP Events on, Trigger Mode Off, then select a file path."}),
        ("mindware", "MindWare via LSL", {"trigger": "none", "lsl_type": "Physio"}, {"id_hint": "physio",
         "desc": "Live physiology from an LSL bridge into the session, on EDGE's clock (MindWare doesn't publish LSL "
                 "itself: set the bridge's stream name or type)."}),
        ("lsl_inlet", "Any LSL stream (EEG, physiology, motion …)", {"stream_type": "EEG"})]),
    ("Camera", [
        ("camera", "Camera (video): webcam, USB or network camera", None, {"keywords": "webcam video film record"})]),
    ("Response box & inputs", [
        ("serial_inputs", "Button box, fMRI buttons or scanner trigger (USB)"),
        ("labjack", "LabJack: buttons, light sensor, TTL in and out"),
        ("parallel_inputs", "Buttons or TTL on a parallel port"), ("voice_key", "Voice key (microphone)")]),
    ("Send triggers to…", [("ttl_serial", "USB trigger box (any)"), ("parallel_port", "Parallel-port TTL")]),
    ("Marker stream", [("lsl_markers", "LSL marker stream (LabRecorder)"),
                       ("udp_messages", "Messages from another program (UDP)")]),
]
SIMULATED_GROUP = "Simulated (for testing)"
OTHER_GROUP = "Other"


def is_simulated(type_name: str) -> bool:
    return type_name.startswith("sim") or type_name in ("mouse_gaze", "ttl_loopback")


def add_device_menu() -> list[dict[str, Any]]:
    """Entries for Add device: {group, type, label, options, id_hint, desc, keywords, expert, feature, unavailable}.

    A kind whose feature is off is left out; ``expert`` entries (simulators) are shown in Expert mode."""
    reg = device_registry()
    out: list[dict[str, Any]] = []

    def offered(t: str) -> bool:
        cls = reg.get(t)
        return cls is not None and (not cls.feature or features.enabled(cls.feature))

    def entry(group: str, t: str, label: str, opts: dict | None = None, meta: dict | None = None,
              expert: bool = False) -> dict[str, Any]:
        cls = reg[t]
        ok, why = cls.available()
        meta = meta or {}
        return {"group": group, "type": t, "label": label, "options": dict(opts or {}),
                "id_hint": meta.get("id_hint"), "desc": meta.get("desc") or cls.description,
                "keywords": meta.get("keywords", ""), "expert": expert, "feature": cls.feature,
                "unavailable": None if ok else (why or "needs an extra package")}

    for group, items in GROUPS:
        if group == "Send triggers to…" and offered("trigger_adapter"):
            for key, t in reg["trigger_adapter"].describe().get("targets", {}).items():
                out.append({**entry(group, "trigger_adapter", t["name"], {"target": key}, {
                    "id_hint": key.split("_")[0] + "_trig", "desc": f"{t['wiring']} Recorded in {t['recorded_as']}."})})
        for t, label, *rest in items:
            if offered(t):
                out.append(entry(group, t, label, *rest))
    listed = {e["type"] for e in out}
    for t in sorted(reg):          # kinds no group names (plug-ins): their description says what they are
        if t in listed or not offered(t) or is_simulated(t):
            continue
        out.append(entry(OTHER_GROUP, t, t.replace("_", " ").capitalize()))
    for t in sorted(reg):
        if is_simulated(t) and offered(t):
            out.append(entry(SIMULATED_GROUP, t, _SIM_LABELS.get(t, t), expert=True))
    return out


_SIM_LABELS = {"sim_eyetracker": "Simulated eye tracker", "sim_eeg": "Simulated EEG", "sim_physio": "Simulated physiology",
               "sim_inputs": "Simulated inputs", "mouse_gaze": "Mouse as an eye tracker",
               "ttl_loopback": "Virtual trigger output", "sim_camera": "Simulated camera"}
