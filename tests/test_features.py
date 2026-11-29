"""Turning features on and off (edge/features.py): the defaults (the assistant off), the user's choice in
features.json, the lab's EDGE_FEATURES (locked), and that a turned-off feature is refused everywhere it can be
reached: the builder's endpoints (403 {error, feature}, behind the request guard), the command line, the MCP tools,
the assistant's primer, the tutorial lists and the builder's own entry points."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from edge import features
from edge.builder.server import BuilderApp, make_handler

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "edge" / "builder" / "static"
OFF_ASSISTANT = "The experiment assistant is turned off. Turn it on in ⋯ › Preferences › Features."

pytestmark = pytest.mark.feature_defaults        # EDGE's own defaults here: the assistant is off


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    monkeypatch.setenv("EDGE_CONFIG_DIR", str(d))
    monkeypatch.delenv("EDGE_FEATURES", raising=False)
    return d


@pytest.fixture
def builder(tmp_path, cfg, monkeypatch):
    hw = tmp_path / "hw.json"
    hw.write_text(json.dumps([{"kind": "audio", "name": "USB Microphone", "index": 3}]))
    from edge import hotplug
    monkeypatch.setenv(hotplug.FAKE_ENV, str(hw))
    root = tmp_path / "ws"
    root.mkdir()
    app = BuilderApp(root)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app
    httpd.shutdown()
    w = getattr(app, "hardware_watcher", None)
    if w is not None:
        w.stop()


def call(url, body=None, headers=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if body is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def edge_cli(*args, env_extra=None, cfg_dir=None):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("EDGE_FEATURES", None)
    if cfg_dir:
        env["EDGE_CONFIG_DIR"] = str(cfg_dir)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-m", "edge", *args], capture_output=True, text=True, env=env, timeout=120)


# ============================================================================ the registry
def test_fresh_install_has_the_assistant_off_and_everything_else_on(cfg):
    assert not (cfg / "features.json").exists()
    rows = {r["id"]: r for r in features.all_features()}
    for fid in ("assistant", "task_library", "defense_adaptations", "plug_and_play", "study_day", "analysis",
                "importers", "surveys", "tutorials"):
        assert fid in rows and rows[fid]["title"] and rows[fid]["description"].endswith(".")
        assert rows[fid]["source"] == "default" and not rows[fid]["locked"]
    assert rows["assistant"]["enabled"] is False and features.enabled("assistant") is False
    assert all(r["enabled"] for k, r in rows.items() if k != "assistant")


def test_set_feature_writes_features_json_in_the_config_folder(cfg):
    row = features.set_feature("assistant", True)
    assert row["enabled"] and row["source"] == "user"
    assert json.loads((cfg / "features.json").read_text()) == {"assistant": True}
    features.set_feature("plug_and_play", False)
    assert not features.enabled("plug_and_play")
    features.set_feature("assistant", False)        # back to the default: nothing kept for it
    assert json.loads((cfg / "features.json").read_text()) == {"plug_and_play": False}
    (cfg / "features.json").write_text(json.dumps({"tutorials": False, "nonsense": True, "surveys": "no"}))
    assert not features.enabled("tutorials") and features.enabled("surveys")      # bad values are ignored
    (cfg / "features.json").write_text("{not json")
    assert features.enabled("tutorials") and not features.enabled("assistant")


def test_unknown_and_lab_set_features_are_refused_clearly(cfg, monkeypatch):
    with pytest.raises(features.FeatureError, match="no feature called 'asistant'.*assistant"):
        features.set_feature("asistant", True)
    with pytest.raises(features.FeatureError):
        features.enabled("nope")
    monkeypatch.setenv("EDGE_FEATURES", "assistant=off, Plug-And-Play = OFF;tutorials=bogus,unknown=on")
    rows = {r["id"]: r for r in features.all_features()}
    assert rows["assistant"]["source"] == "lab" and rows["assistant"]["locked"] and not rows["assistant"]["enabled"]
    assert rows["plug_and_play"]["locked"] and not rows["plug_and_play"]["enabled"]
    assert rows["tutorials"]["source"] == "default"
    with pytest.raises(features.FeatureError, match="set by your lab"):
        features.set_feature("assistant", True)


def test_the_lab_setting_wins_over_the_file(cfg, monkeypatch):
    features.set_feature("task_library", False)
    monkeypatch.setenv("EDGE_FEATURES", "task_library=on,assistant=on")
    assert features.enabled("task_library") and features.enabled("assistant")
    assert {r["id"]: r["source"] for r in features.all_features()}["task_library"] == "lab"


# ============================================================================ the builder's endpoints
def test_features_endpoint_lists_and_changes_them(builder, monkeypatch):
    base, _ = builder
    code, r = call(base + "/api/features")
    assert code == 200 and {f["id"]: f["enabled"] for f in r["features"]}["assistant"] is False
    code, r = call(base + "/api/features", {"id": "assistant", "enabled": True})
    assert code == 200 and r["feature"]["enabled"] and features.enabled("assistant")
    assert call(base + "/api/assistant/status")[0] == 200
    code, r = call(base + "/api/features", {"id": "assistant", "enabled": False})
    assert code == 200 and not features.enabled("assistant")
    assert call(base + "/api/features", {"id": "nope", "enabled": True})[0] == 400
    assert call(base + "/api/features", {"id": "assistant", "enabled": "yes"})[0] == 400
    req = urllib.request.Request(base + "/api/features", data=b'{"id":"assistant","enabled":true}', method="POST",
                                 headers={"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 415 and not features.enabled("assistant")
    monkeypatch.setenv("EDGE_FEATURES", "assistant=off")
    code, r = call(base + "/api/features", {"id": "assistant", "enabled": True})
    assert code == 400 and "set by your lab" in r["error"]
    assert next(f for f in call(base + "/api/features")[1]["features"] if f["id"] == "assistant")["locked"]


OFF_ENDPOINTS = [
    ("assistant", "GET", "/api/assistant/status", None),
    ("assistant", "POST", "/api/assistant/ask", {"experiment": {}, "message": "hi"}),
    ("assistant", "POST", "/api/assistant/config", {"provider": "ollama"}),
    ("study_day", "GET", "/api/studyday/queue?path=x/x.yaml", None),
    ("study_day", "POST", "/api/studyday/notes", {"session": "x", "op": "add", "text": "hi"}),
    ("task_library", "POST", "/api/library/new", {"id": "stroop"}),
    ("analysis", "GET", "/api/analysis_info?path=data/x", None),
    ("analysis", "POST", "/api/analyze", {"path": "data/x", "kind": "fixations"}),
    ("importers", "POST", "/api/import", {"source": "imports/x/source"}),
    ("surveys", "POST", "/api/survey/render", {"spec": {"questions": []}}),
    ("surveys", "POST", "/api/survey/instrument", {"id": "phq9"}),
    ("tutorials", "GET", "/api/help/tutorials", None),
    ("tutorials", "GET", "/api/help/tutorial?id=first", None),
]


@pytest.mark.parametrize("fid,method,path,body", OFF_ENDPOINTS, ids=[f"{x[0]}:{x[2]}" for x in OFF_ENDPOINTS])
def test_a_turned_off_feature_answers_403_with_its_name(builder, fid, method, path, body):
    base, app = builder
    if fid != "assistant":
        features.set_feature(fid, False)
    code, r = call(base + path, body, method=method)
    assert code == 403, r
    assert r == features.refusal(fid) and set(r) == {"error", "feature"} and r["feature"] == fid
    assert r["error"].endswith("Turn it on in ⋯ › Preferences › Features.")
    if fid == "assistant":
        assert r["error"] == OFF_ASSISTANT
        assert app.assistant is None                       # no assistant code ran
    # the request guard comes first: another site's request is refused for that reason, not the feature
    code, r = call(base + path, body, method=method,
                   headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert code == 403 and "cross-site" in r["error"] and "feature" not in r


def test_an_edge_bundle_still_opens_with_importers_off(builder):
    base, _ = builder
    features.set_feature("importers", False)
    code, r = call(base + "/api/import", {"source": "nothing.edgez"})
    assert code != 403 and r.get("feature") is None


def test_the_task_library_turned_off_shows_nothing(builder):
    base, _ = builder
    code, r = call(base + "/api/library")
    assert code == 200 and r["enabled"] and r["tasks"] and r["adaptations"] and r["themes"]
    features.set_feature("task_library", False)
    code, r = call(base + "/api/library")
    assert code == 200 and r["enabled"] is False and r["tasks"] == [] and r["categories"] == []


def test_without_operational_adaptations_the_library_hides_them(builder):
    from edge import library
    base, app = builder
    features.set_feature("defense_adaptations", False)
    code, r = call(base + "/api/library")
    assert code == 200 and r["tasks"] and r["themes"] == [] and r["adaptations"] is False
    assert not any(t["domain"] for t in r["tasks"]) and not any(t["adaptations"] for t in r["tasks"])
    assert not any(t.domain for t in library.list_tasks())
    with pytest.raises(library.LibraryError, match="turned off"):
        library.get_task("nback2_ops")
    code, r = call(base + "/api/library/new", {"id": "nback2_ops"})
    assert code == 400 and "turned off" in r["error"]
    assert library.get_task("nback2").adaptations == []
    assert library.list_tasks(domain="defense") == []
    features.set_feature("defense_adaptations", True)
    assert library.get_task("nback2").adaptations            # the cached tasks were not changed


def test_plug_and_play_off_never_starts_the_watcher(builder):
    base, app = builder
    features.set_feature("plug_and_play", False)
    code, r = call(base + "/api/hardware/events")
    assert code == 200 and r["enabled"] is False
    code, r = call(base + "/api/hardware/status", {"devices": [{"id": "mic", "type": "microphone"}]})
    assert code == 200 and r["enabled"] is False and r["status"] == {}
    assert getattr(app, "hardware_watcher", None) is None
    code, r = call(base + "/api/hardware/now")              # Find devices: one look when asked, like `edge scan`
    assert code == 200 and [it["kind"] for it in r["connected"]] == ["audio"]
    assert getattr(app, "hardware_watcher", None) is None
    features.set_feature("plug_and_play", True)
    code, r = call(base + "/api/hardware/events")
    assert code == 200 and "enabled" not in r and app.hardware_watcher.running
    code, r = call(base + "/api/features", {"id": "plug_and_play", "enabled": False})
    assert code == 200 and not app.hardware_watcher.running      # turned off: it stops at once


def test_tutorial_lists_follow_the_features(builder, monkeypatch):
    base, _ = builder
    ids = [t["id"] for t in call(base + "/api/help/tutorials")[1]["tutorials"]]
    assert "assistant_basics" not in ids and "first_experiment" in ids
    code, r = call(base + "/api/help/tutorial?id=assistant_basics")
    assert code == 403 and r == features.refusal("assistant")
    hits = call(base + "/api/help/search?q=assistant+panel+preview+apply")[1]["results"]
    assert not any(h["topic"] == "tutorial" and h["anchor"] == "assistant_basics" for h in hits)
    features.set_feature("assistant", True)
    ids = [t["id"] for t in call(base + "/api/help/tutorials")[1]["tutorials"]]
    assert "assistant_basics" in ids
    assert call(base + "/api/help/tutorial?id=assistant_basics")[0] == 200


# ============================================================================ command line
def test_cli_lists_enables_and_disables(tmp_path):
    cfg = tmp_path / "cfg"
    r = edge_cli("features", cfg_dir=cfg)
    assert r.returncode == 0 and re.search(r"assistant\s+off\s+Experiment assistant", r.stdout)
    r = edge_cli("assistant", "test", cfg_dir=cfg)
    assert r.returncode != 0 and "turned off" in r.stderr and "edge features enable assistant" in r.stderr
    r = edge_cli("features", "enable", "assistant", cfg_dir=cfg)
    assert r.returncode == 0 and json.loads((cfg / "features.json").read_text()) == {"assistant": True}
    r = edge_cli("features", "--json", cfg_dir=cfg)
    rows = {f["id"]: f for f in json.loads(r.stdout)["features"]}
    assert rows["assistant"]["enabled"] and rows["assistant"]["source"] == "user"
    r = edge_cli("features", "disable", "task_library", cfg_dir=cfg)
    assert r.returncode == 0
    r = edge_cli("library", "list", cfg_dir=cfg)
    assert r.returncode != 0 and "Task library is turned off" in r.stderr
    assert edge_cli("features", "enable", "nope", cfg_dir=cfg).returncode != 0
    r = edge_cli("features", "enable", "plug_and_play", cfg_dir=cfg, env_extra={"EDGE_FEATURES": "plug_and_play=off"})
    assert r.returncode != 0 and "set by your lab" in r.stderr
    r = edge_cli("features", cfg_dir=cfg, env_extra={"EDGE_FEATURES": "plug_and_play=off"})
    assert re.search(r"plug_and_play\s+off .*set by your lab", r.stdout)


def test_cli_commands_of_turned_off_features_refuse(tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "features.json").write_text(json.dumps({"importers": False, "tutorials": False, "analysis": False}))
    for args, fid in ((["import", "x.psyexp"], "importers"), (["tutorial"], "tutorials"),
                      (["analyze", "fixations", "x"], "analysis")):
        r = edge_cli(*args, cfg_dir=cfg)
        assert r.returncode != 0 and f"edge features enable {fid}" in r.stderr, (args, r.stderr)
    (cfg / "features.json").write_text("{}")
    r = edge_cli("tutorial", cfg_dir=cfg)
    assert r.returncode == 0 and "first_experiment" in r.stdout and "assistant_basics" not in r.stdout
    r = edge_cli("tutorial", "assistant_basics", "--print", cfg_dir=cfg)
    assert r.returncode != 0 and "edge features enable assistant" in r.stderr


def test_run_once_refuses_without_the_assistant(cfg, tmp_path):
    from edge.assistant import AssistantError, run_once
    with pytest.raises(AssistantError, match="turned off"):
        run_once(tmp_path / "x.yaml", "add a practice block")


# ============================================================================ MCP and the assistant's primer
def _mcp_call(server, tool, **args):
    res = asyncio.run(server.call_tool(tool, args))
    if isinstance(res, tuple):
        s = res[1]
        return s["result"] if set(s) == {"result"} else s
    return json.loads(res[0].text)


def test_mcp_tools_respect_the_features(cfg, tmp_path):
    pytest.importorskip("mcp")
    from edge.mcp_server import create_server
    server = create_server(tmp_path)
    r = _mcp_call(server, "list_features")
    assert {f["id"]: f["enabled"] for f in r["features"]}["assistant"] is False
    assert _mcp_call(server, "list_library", search="stroop")["tasks"]
    for fid, tool, args in (("task_library", "list_library", {}), ("task_library", "create_from_library", {"task": "stroop"}),
                            ("surveys", "survey_library", {}), ("importers", "import_experiment", {"source": "x.psyexp"}),
                            ("tutorials", "list_tutorials", {})):
        features.set_feature(fid, False)
        r = _mcp_call(server, tool, **args)
        assert r["ok"] is False and r["feature"] == fid and "turned off" in r["error"], (tool, r)
        features.set_feature(fid, True)
    assert not (tmp_path / "stroop").exists()
    assert "assistant_basics" not in [t["id"] for t in _mcp_call(server, "list_tutorials")["tutorials"]]


def test_primer_leaves_out_turned_off_libraries(cfg):
    from edge.assistant.primer import build_primer
    full = build_primer()
    assert "Task library" in full and "Questionnaires in the survey library" in full
    features.set_feature("task_library", False)
    features.set_feature("surveys", False)
    less = build_primer()
    assert "Task library" not in less and "Questionnaires in the survey library" not in less


# ============================================================================ the builder's entry points (static)
def _src(name):
    return (STATIC / name).read_text(encoding="utf-8")


def test_assistant_js_loads_only_when_turned_on():
    html = _src("index.html")
    assert "assistant.js" not in html and "assistant.css" not in html
    app = _src("app.js")
    assert 'if (featureOn("assistant")) await loadAssistant();' in app
    assert 'sc.src = "/static/assistant.js"' in app
    assert re.search(r'const assistantOn = \(\) => featureOn\("assistant"\) &&', app)
    asst = _src("assistant.js")
    assert 'if (EDGE.feature && !EDGE.feature("assistant")) throw' in asst          # nothing sent once turned off
    assert asst.count('feature: "assistant"') >= 2                                  # its Ctrl+K actions
    assert 'only !== "add" && assistantOn()' in app                                  # no "Ask the assistant" row


def test_entry_points_are_guarded_by_their_feature():
    app, build, simple, survey = _src("app.js"), _src("build.js"), _src("simple.js"), _src("survey.js")
    library, hardware, inspector = _src("library.js"), _src("hardware.js"), _src("inspector.js")
    # Home: library and import cards; the Describe box is emptied when the assistant is off
    assert 'withLib ? card("home-library"' in app and 'withImport ? homeImportTarget(imp2)' in app
    assert 'withLib ? chip("home-library"' in app
    assert "the assistant was turned off" in app
    # Ctrl+K actions and the app bar / menu Import buttons
    assert '{icon: "book", feature: "task_library"}' in app and '{icon: "import", feature: "importers"}' in app
    assert 'if (it.feature && !featureOn(it.feature)) continue;' in app
    assert '$("#appbar-import").hidden = $("#btn-import").hidden = !featureOn("importers")' in app
    # Data page: no Eye & signals tab, no notes; Run page: no study-day card or console
    assert 'featureOn("analysis") ? api(`/api/analysis_info' in app
    assert 'featureOn("study_day") && typeof sessionNotesBox' in app
    assert 'const sdOn = () => typeof studyDayCard === "function" && EDGE.feature("study_day");' in simple
    assert simple.count("sdOn()") >= 5 and "typeof studyDayCard === \"function\" ? studyDayCard()" not in simple
    # surveys: no palette item, no editor or questionnaire library
    assert 'const FEATURE_TYPES = {survey: "surveys"};' in app and build.count("typeOff(type)") >= 2
    assert survey.count('EDGE.feature("surveys")') >= 4 and 'EDGE.feature("surveys")' in simple
    # tutorials, task library, plug and play, the assistant elsewhere
    assert 'if (!featureOn("tutorials")) return toast(' in app and 'featureOn("tutorials")) { S.tutorials = []' in app
    assert 'if (!EDGE.feature("task_library")) return toast(' in library
    assert 'if (HW.polling || !EDGE.feature("plug_and_play")) return;' in hardware
    assert 'EDGE.on("features"' in hardware
    assert 'const buildAssistant = () => (!EDGE.feature("assistant") ? null' in build
    assert 'const inspAssistant = () => (!EDGE.feature("assistant") ? null' in inspector
    # Preferences › Features: a switch per feature, lab-set rows locked, applied without a reload
    assert 'row("Features", featuresBlock(' in app and '"Set by your lab"' in app
    assert "if (f.locked) sw.switchButton.disabled = true;" in app
    assert 'EDGE.emit("features", {on: {...FEAT.on}, changed});' in app


def test_the_assistant_tutorial_requires_the_assistant():
    import yaml
    t = yaml.safe_load((ROOT / "edge" / "tutorials" / "10_assistant.yaml").read_text(encoding="utf-8"))
    assert t["requires"] == "assistant"
