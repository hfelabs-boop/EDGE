"""Usability review fixes U-05 (live timing & sound health, sound as a must-fix before a real run) and U-08
(Add device offers every kind, cameras included, and follows the feature switches)."""

from __future__ import annotations

import pytest

from edge.devices import device_registry
from edge.devices.menu import add_device_menu, is_simulated


# ------------------------------------------------------------------------------------------------ U-08 Add device
def test_add_device_offers_every_kind_the_kind_dropdown_offers(monkeypatch):
    monkeypatch.setenv("EDGE_FEATURES", "assistant=on,cameras=on")
    menu = add_device_menu()
    assert {e["type"] for e in menu} == set(device_registry())      # nothing the Kind drop-down lists is missing
    cam = [e for e in menu if e["type"] == "camera"]
    assert cam and not cam[0]["expert"] and cam[0]["feature"] == "cameras"
    for word in ("camera", "webcam", "video"):              # what people search for finds it, in Simple mode too
        assert word in f"{cam[0]['label']} {cam[0]['keywords']} {cam[0]['desc']}".lower()
    # the simulators are the Expert-mode ones, and only they
    assert {e["type"] for e in menu if e["expert"]} == {t for t in device_registry() if is_simulated(t)}


def test_add_device_leaves_out_kinds_whose_feature_is_off(monkeypatch):
    monkeypatch.setenv("EDGE_FEATURES", "assistant=on,cameras=off")
    types = {e["type"] for e in add_device_menu()}
    assert "camera" not in types and "sim_camera" not in types
    assert "tobii" in types


def test_builder_schema_carries_the_device_menu_and_device_features(monkeypatch):
    from edge.builder.server import schema
    monkeypatch.setenv("EDGE_FEATURES", "assistant=on,cameras=on")
    sc = schema()
    assert any(e["type"] == "camera" for e in sc["device_menu"])
    assert sc["devices"]["camera"]["feature"] == "cameras"      # the Kind drop-down hides it when Cameras is off
    assert "feature" not in sc["devices"]["tobii"]
    targets = [e for e in sc["device_menu"] if e["type"] == "trigger_adapter"]
    assert {e["options"]["target"] for e in targets} == set(sc["devices"]["trigger_adapter"]["targets"])


# ------------------------------------------------------------------------------- U-05 timing & sound, live and before
SOUND = [{"type": "sound", "id": "beep", "sound": 440, "duration": 0.2}]
TEXT = [{"type": "text", "id": "t", "text": "hi", "duration": 1}]


def _exp(components):
    from edge.model import Experiment
    return Experiment.from_dict({"name": "x", "routines": {"trial": {"components": components}}, "flow": ["trial"]})


def test_sound_sources_names_sounds_and_videos_with_sound():
    from edge.syscheck import sound_sources
    exp = _exp(SOUND + [{"type": "movie", "id": "clip", "file": "a.mp4"},
                        {"type": "movie", "id": "mute", "file": "b.mp4", "volume": 0}] + TEXT)
    assert sound_sources(exp) == ["Sound “beep” on “trial”", "the video “clip” on “trial” (its sound)"]
    assert sound_sources(_exp(TEXT)) == []


def test_no_sound_device_is_a_must_fix_when_the_experiment_plays_sounds():
    from edge.syscheck import check_graphics_and_sound
    silent = {"renderer": "NVIDIA GeForce", "audio": "SilentDriver"}
    c = {x.id: x for x in check_graphics_and_sound(["Sound “beep” on “trial”"], silent)}["sound_device"]
    assert c.level == "error" and c.must_fix and "beep" in c.detail and "hear nothing" in c.title
    assert "Test run" in c.fix                       # how to try it without sound
    c = {x.id: x for x in check_graphics_and_sound([], silent)}["sound_device"]
    assert c.level == "info" and not c.must_fix       # no sounds: nothing to fix


def test_preflight_lists_must_fix_items(tmp_path, monkeypatch):
    import yaml
    from edge import preflight, syscheck
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump({"name": "s", "routines": {"trial": {"components": SOUND + [
        {"type": "keyboard", "id": "resp", "keys": ["space"], "end_routine": True}]}}, "flow": ["trial"]}))
    monkeypatch.setattr(syscheck, "run_checks", lambda exp, **kw: syscheck.check_graphics_and_sound(
        syscheck.sound_sources(exp), {"renderer": "NVIDIA", "audio": "SilentDriver"}))
    res = preflight.run_preflight(p, golden=False, save=False, devices=False)
    assert res["verdict"] == "no-go"
    assert res["must_fix"] == ["No sound device: participants would hear nothing"]
    comp = next(s for s in res["sections"] if s["id"] == "computer")
    assert comp["items"][0]["must_fix"] is True


def _monitor(components, audio_driver=None, intervals=0, dropped=0):
    from types import SimpleNamespace
    from edge.monitor import Monitor
    backend = SimpleNamespace(refresh_rate=60.0, diagnostics={"audio_driver": audio_driver} if audio_driver else {})
    sess = SimpleNamespace(exp=_exp(components), devices={}, data=None, backend=backend,
                           frame_intervals=[1 / 60] * intervals, dropped_frames=dropped)
    return Monitor(sess, emit=lambda e: None)


def test_live_timing_health_turns_amber_then_red():
    assert _monitor(SOUND, intervals=30).timing_health()["status"] == "wait"         # too early to say
    assert _monitor(SOUND, intervals=1000, dropped=3).timing_health()["status"] == "ok"
    amber = _monitor(SOUND, intervals=1000, dropped=20).timing_health()
    assert amber["status"] == "warning" and amber["dropped_pct"] == 2.0 and "2.0 %" in amber["message"]
    red = _monitor(SOUND, intervals=1000, dropped=276).timing_health()
    assert red["status"] == "error" and "27.6 %" in red["message"] and "not reliable" in red["message"]


def test_live_sound_health():
    bad = _monitor(SOUND, audio_driver="SilentDriver").sound_health()
    assert bad["status"] == "error" and bad["needed"] and "No sound device" in bad["message"]
    assert _monitor(TEXT, audio_driver="SilentDriver").sound_health()["status"] == "off"
    assert _monitor(SOUND, audio_driver="PulseAudioDriver").sound_health()["status"] == "ok"
    assert _monitor(SOUND).sound_health()["status"] == "unknown"       # headless: can't tell


def test_the_runner_publishes_health_every_second():
    import threading
    import time
    m = _monitor(SOUND, "SilentDriver", 600, 60)
    got = []
    m.emit, m.interval, m.quality_interval = got.append, 0.01, 0
    t = threading.Thread(target=m._health_loop, daemon=True)
    t.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not any(e["type"] == "health" for e in got):
        time.sleep(0.01)
    m._stop.set()
    t.join(1)
    ev = next(e for e in got if e["type"] == "health")
    assert ev["timing"]["status"] == "error" and ev["sound"]["status"] == "error"
