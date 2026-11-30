"""U-03 / U-04 / U-07 of the usability review: plain YAML errors on the right line, unreadable experiment files
listed with a way to fix them (and recognised by Import), History entries that say what changed, automatic
saves that don't flood History, and a restore that can be undone."""

from __future__ import annotations

import copy
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from edge import storage
from edge.builder.server import BuilderApp, make_handler
from edge.templates import TEMPLATES

BROKEN = "settings:\n  name: broken\n  window: [800, 600\nroutines:\n  - name: x\n    components: : :\n"


def stroop() -> dict:
    return copy.deepcopy(TEMPLATES["stroop"])


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    root = tmp_path / "ws"
    root.mkdir()
    app = BuilderApp(root)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", root
    httpd.shutdown()


def call(url, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {},
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


# ------------------------------------------------------------------ YAML errors (U-03, U-04)
@pytest.mark.parametrize("text, line, words", [
    ("name: x\nflow: []\nbad: [unclosed\n", 3, "never closed"),            # was reported on line 4, past the end
    ("name: x\nflow: []\nbad: [unclosed\n\n\n", 3, "list that starts with “[” on line 3"),
    ("a: \"abc\n", 1, "quote"),
    ("a:\n  b: 1\n c: 2\n", 3, "indentation"),
    ("\ta: 1\n", 1, "tab"),
    (BROKEN, 4, "comma"),
])
def test_yaml_errors_are_plain_and_on_a_line_of_the_file(text, line, words):
    with pytest.raises(storage.DocumentError) as e:
        storage.loads(text, "yaml", "x.yaml")
    assert e.value.line == line and words in str(e.value) and words in e.value.problem
    assert e.value.line <= len(text.splitlines())
    assert f"line {line}" in str(e.value)


def test_from_yaml_reports_line_and_column(server):
    base, _ = server
    code, r = call(base + "/api/from_yaml", {"yaml": "name: x\nflow: []\nbad: [unclosed\n"})
    assert code == 400 and r["line"] == 3 and r["column"] >= 1 and "never closed" in r["problem"]


# ------------------------------------------------------------------ unreadable files (U-04)
def test_unreadable_experiment_files_are_listed_with_their_error(server):
    base, root = server
    storage.save_document(root / "good" / "good.yaml", stroop())
    (root / "broken").mkdir()
    (root / "broken" / "broken.yaml").write_text(BROKEN)
    (root / "good" / "notes.yaml").write_text("just: [a list\n")          # not an experiment: stays out
    code, r = call(base + "/api/files")
    assert code == 200 and [f["path"] for f in r["files"]] == ["good/good.yaml"]
    assert [u["path"] for u in r["unreadable"]] == ["broken/broken.yaml"]
    u = r["unreadable"][0]
    assert u["line"] == 4 and "comma" in u["problem"] and str(root) not in u["error"]


def test_fix_the_text_of_an_unreadable_file(server):
    base, root = server
    (root / "broken").mkdir()
    f = root / "broken" / "broken.yaml"
    f.write_text(BROKEN)
    code, r = call(base + "/api/source_text?path=broken/broken.yaml")
    assert code == 200 and r["text"] == BROKEN and r["ok"] is False and r["line"] == 4
    still = BROKEN.replace("[800, 600", "[800, 600]")
    code, r = call(base + "/api/source_text?path=broken/broken.yaml", {"text": still})
    assert code == 200 and r["ok"] is False and r["line"] == 6 and f.read_text() == still
    fixed = "name: broken\nsettings:\n  window: {size: [800, 600]}\nroutines:\n  x:\n    components: []\nflow: [x]\n"
    code, r = call(base + "/api/source_text?path=broken/broken.yaml", {"text": fixed})
    assert code == 200 and r["ok"] is True and f.read_text() == fixed
    assert storage.list_backups(f)                     # the earlier text is kept
    code, r = call(base + "/api/files")
    assert [x["path"] for x in r["files"]] == ["broken/broken.yaml"] and not r["unreadable"]
    # only experiment files, inside the folder
    (root / "notes.txt").write_text("x")
    assert call(base + "/api/source_text?path=notes.txt")[0] == 400
    assert call(base + "/api/source_text?path=../x.yaml")[0] in (400, 403)


def test_import_recognises_edge_yaml_and_reports_its_mistake(server):
    base, root = server
    up = root / "imports" / "broken" / "source"
    up.mkdir(parents=True)
    (up / "broken.yaml").write_text(BROKEN)
    code, r = call(base + "/api/import", {"source": "imports/broken/source", "out": "imports/broken", "main": "broken.yaml"})
    assert code == 200, r
    assert r["edge"] and r["unreadable"] and r["line"] == 4 and "comma" in r["problem"]
    assert r["path"] == "broken/broken.yaml" and (root / r["path"]).read_text() == BROKEN
    assert "PsychoPy" not in json.dumps(r)
    # a readable EDGE file is simply added, with the files next to it
    up = root / "imports" / "stroop" / "source"
    (up / "img").mkdir(parents=True)
    (up / "img" / "a.png").write_bytes(b"png")
    storage.save_document(up / "stroop.yaml", stroop())
    code, r = call(base + "/api/import", {"source": "imports/stroop/source", "out": "imports/stroop", "main": "stroop.yaml"})
    assert code == 200 and r["edge"] and not r.get("unreadable") and r["path"] == "stroop/stroop.yaml"
    assert (root / "stroop" / "img" / "a.png").is_file() and not (root / "imports" / "stroop").exists()


# ------------------------------------------------------------------ History (U-07)
def test_describe_changes():
    a = stroop()
    b = copy.deepcopy(a)
    b["routines"]["pause"] = {"components": []}
    del b["routines"]["feedback"]
    b["routines"]["trial"]["components"][1]["height"] = 80
    b["routines"]["trial"]["components"].append({"id": "pic", "type": "image"})
    b["settings"]["window"]["background"] = "#000000"
    loop = next(n for n in b["flow"] if isinstance(n, dict))
    loop["conditions"] = loop["conditions"][:3]
    got = storage.describe_changes(a, b)
    assert "Added screen “pause”" in got and "Removed screen “feedback”" in got
    assert "Changed “stimulus” on screen “trial”" in got and "Added “pic” to screen “trial”" in got
    assert "Changed the trial list “trials”" in got and "Changed the experiment settings" in got
    assert storage.describe_changes(None, a) == ["Created"] and storage.describe_changes(a, a) == []
    d = copy.deepcopy(a)                     # a screen added at the end: no "order changed", {} is no variables
    d["routines"]["p"] = {"components": []}
    d["flow"].append("p")
    d["variables"], d["devices"] = {}, []
    assert storage.describe_changes(a, d) == ["Added screen “p”"]
    d["flow"].insert(0, d["flow"].pop())
    assert storage.describe_changes(a, d) == ["Added screen “p”"]
    e = copy.deepcopy(a)
    e["flow"].insert(0, e["flow"].pop())
    assert storage.describe_changes(a, e) == ["Changed the order of the experiment"]
    c = copy.deepcopy(a)
    c["routines"]["end"] = c["routines"].pop("thanks")
    assert storage.describe_changes(a, c)[0] == "Renamed screen “thanks” to “end”"
    many = copy.deepcopy(a)
    many["routines"].update({f"s{i}": {"components": []} for i in range(20)})
    assert len(storage.describe_changes(a, many)) == 12 and "more changes" in storage.describe_changes(a, many)[-1]


def test_versions_say_what_changed_and_mark_the_current_one(tmp_path):
    f = tmp_path / "s" / "s.yaml"
    a = stroop()
    storage.save_document(f, a, label="wizard")
    b = copy.deepcopy(a)
    b["routines"]["pause"] = {"components": []}
    storage.save_document(f, b, label="builder")
    v = storage.list_versions(f)
    assert [x["current"] for x in v] == [True, False]
    assert v[0]["label"] == "builder" and v[0]["summary"] == ["Added screen “pause”"] and v[0]["id"] is None
    assert v[1]["label"] == "wizard" and v[1]["summary"] == ["Created"]
    assert len(v[0]["time"]) == 19                        # seconds included
    assert v[1]["id"] == storage.list_backups(f)[0]["id"]


def test_versions_without_records_work_out_their_summary(tmp_path):
    """Versions saved before History kept summaries (or edited in a text editor) get one from the files."""
    f = tmp_path / "s" / "s.yaml"
    a = stroop()
    storage.save_document(f, a)
    b = copy.deepcopy(a)
    del b["routines"]["feedback"]
    storage.save_document(f, b, label="replaced source")
    storage._index_path(f).unlink()
    v = storage.list_versions(f)
    assert v[0]["summary"] == ["Removed screen “feedback”"] and v[0]["label"] == "replaced source"


def test_automatic_saves_keep_one_version_per_window(tmp_path, monkeypatch):
    f = tmp_path / "s" / "s.yaml"
    doc = stroop()
    storage.save_document(f, doc, label="builder")
    for i in range(5):
        doc = copy.deepcopy(doc)
        doc["routines"][f"s{i}"] = {"components": []}
        storage.save_document(f, doc, label="autosave", auto=True)
    assert len(storage.list_backups(f)) == 1                # the version before the edits, not one per edit
    v = storage.list_versions(f)
    assert v[0]["auto"] and len(v[0]["summary"]) == 5       # everything since the kept version
    storage.save_document(f, doc | {"description": "x"}, label="builder")    # a save by hand always keeps one
    assert len(storage.list_backups(f)) == 2
    monkeypatch.setattr(storage, "AUTOSAVE_WINDOW", 0.0)    # after the window, the next automatic save keeps one
    storage.save_document(f, doc | {"description": "y"}, label="autosave", auto=True)
    storage.save_document(f, doc | {"description": "z"}, label="autosave", auto=True)
    assert len(storage.list_backups(f)) == 4


def test_restore_can_be_undone_and_is_labelled(tmp_path):
    f = tmp_path / "s" / "s.yaml"
    a = stroop()
    storage.save_document(f, a)
    b = copy.deepcopy(a)
    b["routines"]["pause"] = {"components": []}
    storage.save_document(f, b)
    old = storage.list_backups(f)[0]["id"]
    ch = storage.version_changes(f, old)
    assert ch["changes"] == ["Added screen “pause”"] and "+  pause:" in ch["diff"] and not ch["same"]
    r = storage.restore_version(f, old)
    assert r["restored"] == old and r["before"] and r["fingerprint"] == storage.fingerprint(f)
    assert "pause" not in storage.load_document(f).doc["routines"]
    v = storage.list_versions(f)
    assert v[0]["label"] == "restored" and v[0]["summary"] == ["Removed screen “pause”"] and v[0]["restored_from"]
    assert v[1]["kept_on_restore"] and v[1]["id"] == r["before"]
    storage.restore_version(f, r["before"])                 # undo the restore
    assert "pause" in storage.load_document(f).doc["routines"]
    assert old in {x["id"] for x in storage.list_backups(f)}    # restoring by id keeps the backup


def test_history_and_restore_through_the_builder(server):
    base, root = server
    code, r = call(base + "/api/experiment?path=s/s.yaml&new=1&label=builder", stroop())
    assert code == 200
    doc = stroop()
    doc["routines"]["pause"] = {"components": []}
    code, r = call(base + f"/api/experiment?path=s/s.yaml&fingerprint={r['fingerprint']}&label=autosave&auto=1", doc)
    assert code == 200
    code, h = call(base + "/api/backups?path=s/s.yaml")
    assert code == 200 and h["versions"][0]["current"] and h["versions"][0]["auto"]
    assert h["versions"][0]["summary"] == ["Added screen “pause”"]
    vid = h["versions"][1]["id"]
    code, ch = call(base + f"/api/version_changes?path=s/s.yaml&id={vid}")
    assert code == 200 and ch["changes"] == ["Added screen “pause”"]
    code, r = call(base + f"/api/restore?path=s/s.yaml&id={vid}", {})
    assert code == 200 and r["before"] and r["fingerprint"]
    code, r2 = call(base + f"/api/restore?path=s/s.yaml&id={r['before']}", {})       # Undo
    assert code == 200 and "pause" in storage.load_document(root / "s" / "s.yaml").doc["routines"]


def test_mcp_and_cli_restore_still_walk_back(tmp_path):
    f = tmp_path / "s" / "s.yaml"
    a = stroop()
    storage.save_document(f, a)
    b = copy.deepcopy(a)
    b["routines"]["pause"] = {"components": []}
    storage.save_document(f, b)
    n = len(storage.list_backups(f))
    storage.restore_backup(f)
    assert "pause" not in storage.load_document(f).doc["routines"]
    assert len(storage.list_backups(f)) == n               # popped one, added the "before restore" copy
    assert os.path.exists(storage._index_path(f))
