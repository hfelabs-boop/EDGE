"""Heuristic review U-02 (a correct answer participants can't give) and U-06 (exporting all sessions with or
without the test runs)."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from edge.engine import dry_run_participant_id, run_experiment
from edge.export import NoSessions, export_many
from edge.model import Experiment
from edge.participant import VirtualParticipant
from edge.report import analyze_session

ROOT = Path(__file__).resolve().parent.parent


def keyboard_exp(tmp_path: Path, correct="$correct_key", keys=("r", "g", "b"), rows=None, **resp) -> Experiment:
    rows = rows if rows is not None else [{"word": "RED", "correct_key": "r"}, {"word": "GREEN", "correct_key": "g"},
                                          {"word": "YELLOW", "correct_key": "y"}]
    doc = {"name": "t", "settings": {"seed": 3},
           "routines": {"trial": {"components": [
               {"id": "stim", "type": "text", "text": "$word"},
               {"id": "resp", "type": "keyboard", "keys": list(keys), "correct": correct, "duration": 2.0,
                "end_routine": True, **resp}]}},
           "flow": [{"loop": "trials", "conditions": rows, "repeats": 4, "children": ["trial"]}]}
    return Experiment.from_dict(doc, base_dir=tmp_path)


def answer_issues(exp):
    return [i for i in exp.validate() if i.where.endswith(".correct") and "can't be given" in i.message]


# ============================================================================ U-02: the check
def test_trial_list_answer_not_among_the_keys_is_an_error_naming_row_and_value(tmp_path):
    (i,) = answer_issues(keyboard_exp(tmp_path))
    assert i.level == "error" and i.where == "routines.trial.resp.correct"
    assert "'y' (row 3)" in i.message and "column 'correct_key'" in i.message and "r, g, b" in i.message
    assert "add y to the keys" in i.hint
    assert i.fix == {"label": "Add y to the keys", "set": {"where": "routines.trial.resp", "prop": "keys",
                                                           "value": ["r", "g", "b", "y"]}}
    assert i.to_dict()["fix"]["set"]["prop"] == "keys"


def test_constant_answer_not_among_the_keys(tmp_path):
    (i,) = answer_issues(keyboard_exp(tmp_path, correct="xx", keys=("space", "f", "j")))
    assert "'xx'" in i.message and "space, f, j" in i.message and "every answer is scored wrong" in i.message


def test_what_is_not_flagged(tmp_path):
    ok_rows = [{"word": "A", "correct_key": "r"}, {"word": "B", "correct_key": "None"}, {"word": "C", "correct_key": ""}]
    assert not answer_issues(keyboard_exp(tmp_path, rows=ok_rows))                       # no-go rows are fine
    assert not answer_issues(keyboard_exp(tmp_path, keys=()))                             # any key counts
    assert not answer_issues(keyboard_exp(tmp_path, correct="$'y' if word == 'RED' else 'r'"))   # a formula
    assert not answer_issues(keyboard_exp(tmp_path, correct="$not_a_column"))
    assert not answer_issues(keyboard_exp(tmp_path, correct="R"))       # spelled differently (its own warning)
    assert not answer_issues(keyboard_exp(tmp_path, correct="enter", keys=("return",)))
    # no issue without a fix: Issue.to_dict stays as it was
    assert "fix" not in Experiment.from_dict({"name": "x", "routines": {}, "flow": []}).validate()[0].to_dict()


def test_gamepad_device_response_and_mouse(tmp_path):
    def one(comp):
        doc = {"name": "t", "devices": [{"id": "box", "type": "sim_inputs"}],
               "routines": {"r": {"components": [{"id": "a", "type": "shape"}, {"id": "b", "type": "shape"},
                                                 {"id": "x", "duration": 1, **comp}]}}, "flow": ["r"]}
        return answer_issues(Experiment.from_dict(doc, base_dir=tmp_path))
    (g,) = one({"type": "gamepad", "buttons": ["a", "b"], "correct": "x"})
    assert "gamepad buttons" in g.message and g.fix["set"]["value"] == ["a", "b", "x"]
    (d,) = one({"type": "device_response", "device": "box", "inputs": ["left", "right"], "correct": "middle"})
    assert d.fix["set"]["prop"] == "inputs"
    (m,) = one({"type": "mouse", "clickable": ["a", "b"], "correct": "c"})
    assert "clicked" in m.message and m.fix is None and "one of a, b" in m.hint
    assert not one({"type": "mouse", "clickable": ["a", "b"], "correct": "a"})


def test_cli_validate_and_preflight_report_it(tmp_path, capsys):
    from edge.cli import main
    d = tmp_path / "stroop"
    shutil.copytree(ROOT / "examples" / "stroop", d)
    with open(d / "stroop.csv", "a", encoding="utf-8") as f:
        f.write("YELLOW,yellow,0,y\n")
    assert main(["validate", str(d / "stroop.yaml")]) != 0
    assert "'y' (row 10)" in capsys.readouterr().out
    from edge.preflight import run_preflight
    res = run_preflight(d / "stroop.yaml", golden=False, computer=False, save=False)
    assert res["verdict"] == "no-go"
    assert "'y' (row 10)" in json.dumps(res)


def test_wizard_uses_the_same_check():
    from edge.pitfalls import missing_answers
    assert missing_answers(["f", "j", "k", "", "none", "k"], ["f", "j"]) == ["k"]
    assert missing_answers(["Enter"], ["return"]) == []


# ============================================================================ U-02: the test-run verdict
def _verdict(tmp_path, exp, accuracy=0.9):
    s = run_experiment(exp, dry_run=True, data_dir=str(tmp_path / "dry"), log=lambda *a: None,
                       virtual_participant=VirtualParticipant(accuracy=accuracy, seed=1))
    return analyze_session(s["data_dir"])["verdict"]


def test_test_run_with_an_answer_no_one_can_give_is_not_ok(tmp_path):
    # a formula the check can't read beforehand: the test run itself notices
    v = _verdict(tmp_path, keyboard_exp(tmp_path, correct="$'y' if word == 'YELLOW' else correct_key"))
    assert not v[0].startswith("OK")
    assert any("'y'" in x and "can't be given" in x and "r, g, b" in x for x in v), v


def test_test_run_scoring_zero_percent_is_not_ok(tmp_path):
    # upper-case answers: a key press is 'r', never 'R'
    v = _verdict(tmp_path, keyboard_exp(tmp_path, correct="$correct_key.upper()"))
    assert any("'R', 'G', 'Y'" in x or ("'R'" in x and "can't be given" in x) for x in v), v
    # a click scored against a target although nothing can be clicked: every answer is wrong
    doc = {"name": "t", "settings": {"seed": 3},
           "routines": {"trial": {"components": [{"id": "click", "type": "mouse", "correct": "$target",
                                                  "duration": 2.0, "end_routine": True}]}},
           "flow": [{"loop": "trials", "conditions": [{"target": "a"}, {"target": "b"}], "repeats": 3,
                     "children": ["trial"]}]}
    v = _verdict(tmp_path, Experiment.from_dict(doc, base_dir=tmp_path))
    assert not v[0].startswith("OK")
    assert any("no answer to 'click' was scored correct in 6 trials" in x for x in v), v


def test_good_test_run_still_ok_and_a_wrong_on_purpose_participant_is_not_flagged(tmp_path):
    rows = [{"word": "RED", "correct_key": "r"}, {"word": "GREEN", "correct_key": "g"}]
    assert _verdict(tmp_path, keyboard_exp(tmp_path, rows=rows))[0].startswith("OK")
    assert _verdict(tmp_path, keyboard_exp(tmp_path, rows=rows), accuracy=0.0)[0].startswith("OK")


# ============================================================================ U-06: test runs in exports
def _sessions(tmp_path):
    exp = keyboard_exp(tmp_path, rows=[{"word": "RED", "correct_key": "r"}])
    data = tmp_path / "data"
    s = run_experiment(exp, dry_run=True, data_dir=str(data), participant={"participant": "007"}, log=lambda *a: None)
    sj = Path(s["data_dir"]) / "session.json"          # stands in for a real participant's session
    meta = json.loads(sj.read_text())
    meta["dry_run"] = False
    sj.write_text(json.dumps(meta))
    run_experiment(exp, dry_run=True, data_dir=str(data / "dry_runs"), log=lambda *a: None)
    run_experiment(exp, dry_run=True, data_dir=str(data / "dry_runs"), log=lambda *a: None)
    return data


def _csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def test_test_runs_get_test_participant_ids(tmp_path):
    data = _sessions(tmp_path)
    pids = sorted(json.loads(p.read_text())["participant"]["participant"] for p in (data / "dry_runs").glob("*/session.json"))
    assert pids == ["test-01", "test-02"]
    assert dry_run_participant_id(data / "dry_runs") == "test-03"
    assert dry_run_participant_id(tmp_path / "nowhere") == "test-01"


def test_export_with_test_runs_has_a_dry_run_column(tmp_path):
    data = _sessions(tmp_path)
    out = export_many(data, ["csv"], tmp_path / "with", include_dry_runs=True, name="all")
    trials = _csv(next(f for f in map(Path, out["files"]) if f.name == "all_trials.csv"))
    assert {(r["participant"], r["dry_run"]) for r in trials} == {("007", "0"), ("test-01", "1"), ("test-02", "1")}
    assert list(trials[0])[:3] == [list(trials[0])[0], "session_folder", "dry_run"]
    summary = _csv(next(f for f in map(Path, out["files"]) if f.name == "all_summary.csv"))
    assert {r["dry_run"] for r in summary} == {"0", "1"}
    dd = _csv(next(f for f in map(Path, out["files"]) if f.name == "all_dictionary.csv"))
    assert any(r["column"] == "dry_run" and "test run" in r["description"] for r in dd)
    # participants only: no test runs, and no dry_run column
    out = export_many(data, ["csv"], tmp_path / "without", name="p")
    trials = _csv(next(f for f in map(Path, out["files"]) if f.name == "p_trials.csv"))
    assert {r["participant"] for r in trials} == {"007"} and "dry_run" not in trials[0]


def test_builder_says_plainly_when_there_is_nothing_to_export(tmp_path):
    from edge.builder.server import BadRequest, BuilderApp
    exp = keyboard_exp(tmp_path, rows=[{"word": "RED", "correct_key": "r"}])
    run_experiment(exp, dry_run=True, data_dir=str(tmp_path / "data" / "dry_runs"), log=lambda *a: None)
    app = BuilderApp(tmp_path)
    with pytest.raises(BadRequest) as e:
        app.export("data", ["csv"], "wide", False)
    msg = str(e.value)
    assert "no participant sessions to export yet" in msg and "only 1 test run" in msg
    assert "--include" not in msg and str(tmp_path) not in msg
    assert app.export("data", ["csv"], "wide", True)["files"]
    # the CLI keeps its own wording (a command-line option is right there)
    with pytest.raises(NoSessions, match="--include-dry-runs"):
        export_many(tmp_path / "data", ["csv"])


def test_default_file_names_tell_the_two_exports_apart(tmp_path):
    data = _sessions(tmp_path)
    only = {Path(f).name for f in export_many(data, ["csv"], tmp_path / "out")["files"]}
    both = {Path(f).name for f in export_many(data, ["csv"], tmp_path / "out", include_dry_runs=True)["files"]}
    assert not only & both and all("_all_with_test_runs_" in f for f in both)
