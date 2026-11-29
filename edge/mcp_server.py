"""EDGE MCP server: build, run and analyze experiments in natural language.

Connect it to Claude Code, Claude Desktop or VS Code (Copilot agent mode / any MCP
client) and ask things like *"make a Stroop task with 3 blocks, Gazepoint eye tracking
and LSL markers, then dry-run it"*. The client's model turns the request into calls
to the tools below; every edit is validated, saved atomically with a backup (so
``undo`` always works) and appears live in an open EDGE builder.

    edge mcp --root /path/to/experiments        # stdio transport (default)

All paths are relative to the workspace root and cannot escape it.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import os
import re
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from . import __version__
from .editing import EditError, ExperimentDoc, undo_edit
from .storage import (ConflictError, DocumentError, dumps, export_bundle, fingerprint, import_bundle,
                      list_backups, loads, restore_backup, save_document)

INSTRUCTIONS = """\
EDGE builds and runs behavioral / eye-tracking / EEG / physiology experiments.
An experiment is a YAML document: settings, devices, routines (screens/events made of
components with timing) and a flow (sequence of routines, loops over condition tables,
if/else branches). String values starting with $ are expressions (e.g. "$word",
"$f'Score: {score}'", "$resp.corr == 1").

Recommended workflow:
1. list_experiments / describe_experiment to see what exists (or create_experiment).
2. Use list_component_types / list_device_types to learn valid properties.
3. Edit with the specific tools, or edit_experiment to apply many operations at once.
   Each edit returns validation issues; fix errors before running.
4. Say what the experiment measures: describe_recording lists everything that will be recorded
   (and suggests measures); set_measures declares outcomes, factors and checks.
5. dry_run to test the whole experiment with simulated devices and a virtual participant;
   read the verdict, the measures and the data preview.
6. After real sessions: list_sessions, analyze_session (includes the measures and their checks), export_data.
Edits are saved immediately with backups; use undo if something went wrong. A call that can't be done
returns {"ok": false, "error": ...} saying what to change, and nothing is saved.
Timing is in seconds; routine t=0 is its first screen flip. A routine needs something that ends it
(a duration, an end_routine response, or end_if).
"""


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.builder_url: str | None = None
        self.runs: dict[str, subprocess.Popen] = {}
        self.run_logs: dict[str, Path] = {}      # pid -> the log of that run (not just the newest log)

    def path(self, rel: str, must_exist: bool = True) -> Path:
        if not rel:
            raise EditError("a path is required")
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise EditError(f"'{rel}' is outside the workspace ({self.root})")
        if must_exist and not p.exists():
            raise EditError(f"'{rel}' does not exist in {self.root}")
        return p

    def rel(self, p: Path) -> str:
        try:
            return str(Path(p).resolve().relative_to(self.root))
        except ValueError:
            return str(p)


def _issues(doc: ExperimentDoc) -> dict[str, Any]:
    issues = doc.validate()
    def line(i: dict[str, Any]) -> str:
        return f"{i['where']}: {i['message']}" + (f" ({i['hint']})" if i.get("hint") else "")
    errors = [line(i) for i in issues if i["level"] == "error"]
    warnings = [line(i) for i in issues if i["level"] == "warning"]
    return {"errors": errors, "warnings": warnings, "valid": not errors}


EXPERIMENT_SUFFIXES = (".yaml", ".yml", ".json")


def _experiment_suffix(path: str) -> None:
    if Path(path).suffix.lower() not in EXPERIMENT_SUFFIXES:
        raise EditError(f"an experiment file name ends in .yaml (e.g. '{Path(path).with_suffix('.yaml').as_posix()}'), "
                        f"not '{Path(path).suffix or '(nothing)'}'")


# edit_experiment accepts the single tools' names for ops and arguments too
OP_ALIASES = {"add_workflow": "add_state_machine", "update_workflow_state": "update_state",
              "add_routine_rule": "add_rule"}
ARG_ALIASES: dict[str, dict[str, str]] = {
    "add_routine": {"routine": "rid", "loop": "parent"},
    "update_routine": {"routine": "rid"},
    "rename_routine": {"routine": "old", "rename_to": "new"},
    "remove_routine": {"routine": "rid"},
    "duplicate_routine": {"routine": "rid"},
    "add_component": {"routine": "rid", "type": "ctype", "id": "cid"},
    "update_component": {"routine": "rid", "id": "cid", "properties": "set_props", "remove": "unset",
                         "rename_to": "new_id"},
    "remove_component": {"routine": "rid", "id": "cid"},
    "move_component": {"routine": "rid", "id": "cid"},
    "insert_flow": {"name": "item"},
    "add_loop": {"loop": "lid", "wrap_existing": "wrap"},
    "update_loop": {"loop": "lid"},
    "set_conditions": {"loop": "lid"},
    "add_device": {"type": "dtype", "id": "did"},
    "update_device": {"id": "did"},
    "remove_device": {"id": "did"},
    "update_settings": {"settings": "patch"},
    "add_state_machine": {"workflow": "mid"},
    "update_state": {"workflow": "mid", "routes": "next"},
    "remove_state": {"workflow": "mid"},
    "add_rule": {"routine": "rid"},
    "remove_rule": {"routine": "rid"},
}

WIZARD_ANSWERS: dict[str, set[str] | None] = {
    "name": None, "description": None, "instructions": None, "thanks": None, "feedback": None,
    "questionnaires": None, "devices": None,
    "stimulus": {"kind", "items"},
    "response": {"kind", "keys", "ticks", "labels"},
    "timing": {"fixation", "stimulus_duration", "response_deadline", "iti"},
    "practice": {"mode", "criterion", "max_rounds", "repeats"},
    "blocks": {"count", "repeats", "order", "break_text"},
}


def _check_wizard_answers(answers: Any) -> None:
    """Wizard answers the assistant got wrong are refused (with the valid names), not silently ignored."""
    import difflib

    def dym(word: str, choices: Any) -> str:
        c = difflib.get_close_matches(word, sorted(choices), 1)
        return f" (did you mean '{c[0]}'?)" if c else ""

    if not isinstance(answers, dict):
        raise EditError("answers must be a mapping, e.g. {\"stimulus\": {\"kind\": \"word\", \"items\": [...]}}")
    for k, v in answers.items():
        if k not in WIZARD_ANSWERS:
            raise EditError(f"the wizard has no answer '{k}'{dym(k, WIZARD_ANSWERS)}; it understands: "
                            f"{', '.join(WIZARD_ANSWERS)}")
        sub = WIZARD_ANSWERS[k]
        if sub is None or v is None:
            continue
        if not isinstance(v, dict):
            raise EditError(f"answer '{k}' must be a mapping with {', '.join(sorted(sub))}")
        for kk in v:
            if kk not in sub:
                raise EditError(f"the wizard has no answer '{k}.{kk}'{dym(kk, sub)}; '{k}' takes {', '.join(sorted(sub))}")
    for sec, keys in (("blocks", ("count", "repeats")), ("practice", ("max_rounds", "repeats"))):
        for kk in keys:
            v = (answers.get(sec) or {}).get(kk)
            if v is None:
                continue
            try:
                n = None if isinstance(v, bool) else float(v)
            except (TypeError, ValueError):
                n = None
            if n is None or n != int(n) or n < 1:
                raise EditError(f"{sec}.{kk} must be a whole number of at least 1, not {v!r:.40}")
    from .devices import device_registry
    reg = device_registry()
    for d in answers.get("devices") or []:
        dtype = d if isinstance(d, str) else (d.get("type") if isinstance(d, dict) else None)
        if dtype not in reg:
            raise EditError(f"unknown device type '{dtype}'{dym(str(dtype), reg)}; available: {', '.join(sorted(reg))}")


def _strict_arguments(mcp: FastMCP) -> None:
    """Refuse misspelled arguments (props instead of properties) instead of silently ignoring them."""
    tm = getattr(mcp, "_tool_manager", None)
    if tm is None or not hasattr(tm, "call_tool"):
        return
    orig = tm.call_tool

    async def call_tool(name: str, arguments: dict[str, Any], *a: Any, **k: Any) -> Any:
        t = tm.get_tool(name)
        known = set(((getattr(t, "parameters", None) or {}).get("properties") or {})) if t else set()
        unknown = [x for x in (arguments or {}) if t is not None and x not in known]
        if unknown:
            import difflib
            hints = [f"'{x}'" + (f" (did you mean '{c[0]}'?)" if (c := difflib.get_close_matches(x, sorted(known), 1)) else "")
                     for x in unknown]
            res = {"ok": False, "error": f"{name} has no argument {', '.join(hints)}; nothing was changed"
                   + ("" if all("did you mean" in h for h in hints) else f" (its arguments: {', '.join(sorted(known))})"),
                   "arguments": sorted(known)}
            convert = k.get("convert_result", a[1] if len(a) > 1 else False)
            return t.fn_metadata.convert_result(res) if convert else res
        return await orig(name, arguments, *a, **k)

    tm.call_tool = call_tool


def _failures_are_errors(mcp: FastMCP) -> None:
    """Tool results with ok=false reach MCP clients with isError=true (the details stay in the result)."""
    try:
        from mcp import types as mt
        handlers = mcp._mcp_server.request_handlers
        orig = handlers[mt.CallToolRequest]
    except (AttributeError, KeyError, ImportError):
        return

    async def handler(req: Any) -> Any:
        res = await orig(req)
        r = getattr(res, "root", None)
        if isinstance(r, mt.CallToolResult) and not r.isError and isinstance(r.structuredContent, dict) \
                and r.structuredContent.get("ok") is False:
            r.isError = True
        return res

    handlers[mt.CallToolRequest] = handler


def create_server(root: str | Path = ".") -> FastMCP:
    ws = Workspace(Path(root))
    mcp = FastMCP("edge", instructions=INSTRUCTIONS)
    mcp._mcp_server.version = __version__       # serverInfo: EDGE's version, not the mcp package's

    def tool(fn: Callable) -> Callable:
        """Register a tool; keep stdout clean (stdio transport) and turn errors into messages."""
        from .diagnostics import ExperimentError
        from .templates import public_templates
        if fn.__doc__ and "{templates}" in fn.__doc__:
            fn.__doc__ = fn.__doc__.replace("{templates}", ", ".join(public_templates()))

        needs = getattr(fn, "_edge_feature", None)      # @feature("…"): refused while that feature is turned off

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    if needs:
                        from . import features
                        if not features.enabled(needs):
                            return features.tool_refusal(needs)
                    return fn(*args, **kwargs)
                except ExperimentError as e:      # already explained in plain words by the engine
                    rep = getattr(e, "report", None) or {}
                    return {"ok": False, "error": str(e), **({"hint": rep["hint"]} if rep.get("hint") else {})}
                except (EditError, DocumentError, ConflictError, ValueError) as e:
                    return {"ok": False, "error": str(e)}
                except (FileNotFoundError, NotADirectoryError, IsADirectoryError, PermissionError) as e:
                    what = next(w for c, w in ((FileNotFoundError, "was not found"),
                                               (NotADirectoryError, "is a file, not a folder"),
                                               (IsADirectoryError, "is a folder, not a file"),
                                               (PermissionError, "can't be opened (no permission)")) if isinstance(e, c))
                    name = ws.rel(Path(e.filename)) if getattr(e, "filename", None) else ""
                    if e.strerror and e.errno and e.strerror != os.strerror(e.errno):   # EDGE's own explanation
                        return {"ok": False, "error": f"{name}: {e.strerror}" if name else e.strerror}
                    return {"ok": False, "error": f"{name} {what}" if name else (e.strerror or str(e))}
                except Exception as e:  # unexpected: give the model enough to report it
                    return {"ok": False, "error": f"{type(e).__name__}: {e}",
                            "trace": traceback.format_exc(limit=3)}
        return mcp.tool()(wrapper)

    def feature(fid: str) -> Callable[[Callable], Callable]:
        """Mark a tool as part of a feature that can be turned off (edge/features.py, `edge features`)."""
        def mark(fn: Callable) -> Callable:
            fn._edge_feature = fid      # type: ignore[attr-defined]
            return fn
        return mark

    def edit(path: str, fn: Callable[[ExperimentDoc], Any], label: str) -> dict[str, Any]:
        doc = ExperimentDoc.open(ws.path(path))
        before = copy.deepcopy(doc.doc)
        result = fn(doc)
        if doc.doc == before and not doc._pending_files:     # e.g. empty properties: no save, no backup
            return {"ok": True, "changes": [], "note": "nothing was changed: the experiment already looks like this",
                    **_issues(doc)}
        doc.save(label)
        out: dict[str, Any] = {"ok": True, "changes": doc.changes, **_issues(doc)}
        if result is not None and not isinstance(result, ExperimentDoc):
            out["result"] = result
        return out

    # ================================================================ discovery
    @tool
    def list_experiments(directory: str = ".") -> dict[str, Any]:
        """List EDGE experiment files (YAML/JSON) in the workspace (or a sub-directory)."""
        base = ws.path(directory)
        found = []
        for p in sorted(base.rglob("*")):
            parts = p.relative_to(ws.root).parts
            if p.suffix.lower() not in EXPERIMENT_SUFFIXES or any(x.startswith(".") for x in parts) \
                    or any((q / "session.json").exists() or q.name == "dry_runs" for q in p.parents
                           if q == ws.root or ws.root in q.parents):     # recorded sessions, not experiments
                continue
            try:
                d = loads(p.read_text(encoding="utf-8"), "json" if p.suffix == ".json" else "yaml")
            except Exception:
                continue
            if "routines" in d or "flow" in d:
                found.append({"path": ws.rel(p), "name": d.get("name"), "description": d.get("description", ""),
                              "routines": len(d.get("routines") or {}), "devices": [x.get("type") for x in d.get("devices") or []]})
        return {"workspace": str(ws.root), "experiments": found}

    @tool
    def list_component_types(type: str = "", category: str = "") -> dict[str, Any]:
        """List component types (stimulus, response, eyetracking, hardware, logic) or show every property
        of one type. Scheduling properties available on all components: start, duration, start_after,
        start_if, stop_if, start_frame, duration_frames, end_routine, disabled, save, marker."""
        from .components import component_registry
        reg = component_registry()
        if type:
            if type not in reg:
                raise EditError(f"unknown component type '{type}'; available: {', '.join(sorted(reg))}")
            return reg[type].describe()
        return {"components": [{"type": k, "category": v.category, "description": v.description}
                               for k, v in sorted(reg.items(), key=lambda kv: (kv[1].category, kv[0]))
                               if not category or v.category == category]}

    @tool
    def list_device_types(type: str = "") -> dict[str, Any]:
        """List hardware drivers (eye trackers, EEG, physiology, LSL, TTL, simulators) or show the options of one."""
        from .devices import device_registry
        reg = device_registry()
        if type:
            if type not in reg:
                raise EditError(f"unknown device type '{type}'; available: {', '.join(sorted(reg))}")
            return reg[type].describe()
        return {"devices": [{"type": k, "capabilities": sorted(v.capabilities), "description": v.description,
                             "available_here": v.available()[0]} for k, v in sorted(reg.items())]}

    @tool
    def list_templates() -> dict[str, Any]:
        """Starter experiments that create_experiment can copy."""
        from .templates import public_templates
        return {k: v.get("description", v["name"]) for k, v in public_templates().items()}

    @tool
    @feature("task_library")
    def list_library(category: str = "", search: str = "", input: str = "", language: str = "", domain: str = "",
                     theme: str = "") -> dict[str, Any]:
        """The task library: ready-made, tested versions of classic paradigms (Stroop, flanker, go/no-go, n-back,
        Simon …), each with instructions, practice, main trials, measures and references. Filter by category
        (Attention, Inhibition and conflict, Cognitive control, Working memory, Vigilance, Decision making, Language,
        Social and implicit, Perception and motor, Problem solving), search words, input (keyboard, mouse, touch,
        keyboard+mouse) or language (en, de …). domain='defense' lists the operational adaptations (same paradigm
        and measures, with operator-style displays; docs/library/DEFENSE.md), theme narrows them to one display theme
        (c2, uav, ew, video). Start from one with create_from_library (theme= picks the adaptation's theme)."""
        from . import library
        try:
            tasks = library.list_tasks(category or None, search or None, input or None, language or None,
                                       domain=domain or None, theme=theme or None)
        except library.LibraryError as e:
            raise EditError(str(e)) from None
        return {"tasks": [t.to_dict(full=False) | {"references": t.references} for t in tasks],
                "categories": [c for c in library.categories() if c["count"]]}

    @tool
    @feature("task_library")
    def create_from_library(task: str, directory: str = ".", name: str = "", theme: str = "") -> dict[str, Any]:
        """Copy a task of the library (see list_library) into a new experiment folder <directory>/<name>/ (name: the
        task's id when left out) with its pictures, sounds, trial lists and a CITATION.md. Never overwrites: an
        existing folder makes the copy <name>_2. theme: for an operational adaptation, the display theme the copy
        starts in (one of its themes; it sets the experiment's variable 'theme'). Returns the new experiment's path,
        outline and what to cite; adapt it with the editing tools and check it with dry_run."""
        from . import library
        try:
            t = library.get_task(task)
            exp = library.copy_task(t.id, ws.path(directory, must_exist=False), name or None, theme=theme or None)
        except library.LibraryError as e:
            raise EditError(str(e)) from None
        doc = ExperimentDoc.open(exp)
        return {"ok": True, "path": ws.rel(exp), "title": t.title, "measures": t.measures, "citation": t.citation(),
                **({"theme": theme or t.themes[0], "themes": t.themes} if t.themes else {}),
                "outline": doc.outline(), **_issues(doc)}

    # ================================================================ whole documents
    @tool
    def create_experiment(path: str, name: str = "", template: str = "", description: str = "") -> dict[str, Any]:
        """Create a new experiment file (e.g. path='stroop/stroop.yaml'), empty or from a template
        ({templates}; see list_templates)."""
        _experiment_suffix(path)
        p = ws.path(path, must_exist=False)
        doc = ExperimentDoc.new(p, name=name or None, template=template or None, description=description)
        doc.save("created")
        return {"ok": True, "path": ws.rel(p), "changes": doc.changes, "outline": doc.outline(), **_issues(doc)}

    @tool
    def create_from_wizard(path: str, answers: dict[str, Any]) -> dict[str, Any]:
        """Build a complete, runnable experiment from plain design answers (the builder's guided wizard).
        answers keys (all optional): name; description; stimulus {kind: word|picture|sound|shape, items:
        [{stimulus, correct, condition}]}; response {kind: keys|buttons|mouse|rating|none (buttons = a response
        box), keys: [..], ticks (rating points), labels (rating end labels)}; timing {fixation, stimulus_duration,
        response_deadline, iti} in seconds; feedback (bool); practice {mode: none|once|until, criterion (0-1),
        max_rounds, repeats}; blocks {count, repeats, order: sequential|random|fullrandom|latin_square|
        counterbalance, break_text}; instructions; thanks; questionnaires [library ids from survey_library, e.g.
        consent, demographics, phq9]; devices [device types]. Unknown keys are refused. 'notes' in the result
        say what was filled in, adjusted or left out, and which files still have to be provided: pass them on.
        Fastest way to a standard trial-based task; refine with other tools."""
        from .wizard import WizardError, build_experiment, estimate, prepare_files
        _experiment_suffix(path)
        _check_wizard_answers(answers)
        p = ws.path(path, must_exist=False)
        if p.exists():
            raise EditError(f"{path} already exists")
        notes: list[str] = []
        try:
            data = build_experiment(answers, notes)
        except WizardError as e:
            raise EditError(str(e)) from None
        save_document(p, data, label="wizard")
        notes += prepare_files(data, p.parent)
        doc = ExperimentDoc.open(p)
        return {"ok": True, "path": ws.rel(p), "estimate": estimate(data, p.parent), "notes": notes,
                "outline": doc.outline(), **_issues(doc)}

    @tool
    def estimate_duration(path: str) -> dict[str, Any]:
        """Expected number of trials and session length in minutes (no run needed)."""
        from .wizard import estimate_experiment
        return estimate_experiment(ExperimentDoc.open(ws.path(path)).experiment())

    @tool
    def describe_experiment(path: str) -> dict[str, Any]:
        """Readable outline of an experiment (devices, flow tree, routines with component timing) plus
        validation issues. Call this before editing."""
        doc = ExperimentDoc.open(ws.path(path))
        from .measures import describe as describe_measures
        from .model import Experiment
        exp = Experiment.from_dict(doc.doc, base_dir=ws.path(path).parent)
        measures = describe_measures(exp)
        return {"outline": doc.outline(), "measures": measures,
                **({} if measures else {"measures_hint": "none declared: use describe_recording / set_measures to "
                                                         "say what this experiment measures"}),
                **_issues(doc), "migrated": doc.changes}

    @tool
    def test_device(path: str, device: str, seconds: float = 3.0, simulate: bool = False) -> dict[str, Any]:
        """Connect one of the experiment's devices for a few seconds: connected or why not, samples per second per
        stream vs nominal, inputs seen (button presses), and whether a test marker was sent / came back. Cameras:
        picture size, measured frames per second, dropped frames, and where a snapshot (PNG) was saved."""
        from .devtest import test_experiment_device
        from .model import Experiment
        res = test_experiment_device(Experiment.load(ws.path(path)), device, seconds, simulate)
        res.pop("snapshot_png", None)        # the picture itself is in the saved file (res["snapshot"])
        return res

    @tool
    def preflight(path: str) -> dict[str, Any]:
        """Go / no-go before collecting data: all validation checks, installed packages for the devices, a full
        virtual-participant test run, declared measures, the lock (versions, files, golden participant) and the
        computer check. Returns verdict (go / go with warnings / no-go) and sections with items to fix."""
        from .preflight import run_preflight
        p = ws.path(path)
        res = run_preflight(p)
        saved = p.with_name(p.stem + ".preflight.json")
        if saved.exists():
            res["saved_to"] = ws.rel(saved)
        res["note"] = ("hints name command-line commands; here use: edge validate -> validate_experiment, "
                       "edge run --dry-run -> dry_run, edge lock -> lock_experiment, edge verify -> verify_experiment, "
                       "edge test-device -> test_device, edge doctor -> check_system")
        return res

    @tool
    def lock_experiment(path: str) -> dict[str, Any]:
        """After piloting: record EDGE/Python/package versions, plugins, fingerprints of every file the experiment
        uses, and a golden participant (a fixed-seed dry run). verify_experiment later catches any change."""
        from .reproduce import lock
        res = lock(ws.path(path))
        if isinstance(res.get("lock"), str):
            res["lock"] = ws.rel(Path(res["lock"]))
        return res

    @tool
    def verify_experiment(path: str) -> dict[str, Any]:
        """Compare the experiment, its files and this computer with its lock: version updates, edited stimuli,
        and whether the golden participant still goes through the same trials (behaviour changes)."""
        from .reproduce import verify
        return verify(ws.path(path))

    @tool
    def support_bundle(path: str, include_data: bool = False) -> dict[str, Any]:
        """Pack what's needed to diagnose a problem (experiment, versions, computer check, devices, the last
        session's report and error report) into a zip, with participant information removed."""
        from .support import make_bundle
        r = make_bundle(ws.path(path), include_data=include_data)
        return {**r, "bundle": ws.rel(Path(r["bundle"])), "session": ws.rel(Path(r["session"])) if r.get("session") else None}

    @tool
    def check_system(path: str = "", fix: bool = False) -> dict[str, Any]:
        """Check this computer for the known causes of bad timing and lost responses: laptop on battery,
        power plan, USB selective suspend (response boxes stop answering), generic display driver (no valid
        refresh rate), several monitors with Windows fullscreen optimizations (freezes, lost first key presses),
        display scaling, FTDI USB-serial latency timer, input method editors, timer resolution. Give an
        experiment path to also check its screen size and devices. fix=True fixes what can be fixed
        automatically (ask the user first: it changes Windows settings)."""
        from .model import Experiment
        from .syscheck import apply_fix, run_checks
        exp = Experiment.load(ws.path(path)) if path else None
        fixed = []
        if fix:
            for c in run_checks(exp):
                if c.fixable and c.level != "ok":
                    try:
                        fixed.append(apply_fix(c.id))
                    except Exception as e:
                        fixed.append(f"could not fix {c.id}: {e}")
        return {"checks": [c.to_dict() for c in run_checks(exp)], "fixed": fixed}

    @tool
    def describe_recording(path: str) -> dict[str, Any]:
        """Everything the experiment will record, before it runs: participant fields, trial-list columns,
        each component's data columns (with meaning and units), device streams (channels, sample rate)
        and files; plus the declared measures and suggested ones. Use it to help the user decide what is
        measured, then set_measures."""
        from .measures import describe as describe_measures, recording_plan, suggest_measures, validate_measures
        from .model import Experiment
        p = ws.path(path)
        exp = Experiment.from_dict(ExperimentDoc.open(p).doc, base_dir=p.parent)
        plan = recording_plan(exp)
        have = {str(m.get("column")) for m in exp.measures or [] if isinstance(m, dict)}
        return {
            "measures": describe_measures(exp),
            "suggested_measures": [m for m in suggest_measures(exp, plan) if m["column"] not in have],
            "measure_issues": [str(i) for i in validate_measures(exp)],
            "participant_fields": plan["participant"],
            "trial_lists": plan["loops"],
            "components": [{"routine": c["routine"], "id": c["id"], "type": c["type"], "saved": c["save"],
                            "columns": {o["column"]: o["desc"] + (f" [{o['units']}]" if o["units"] else "") for o in c["outputs"]}}
                           for c in plan["components"] if c["outputs"]],
            "variables": plan["variables"],
            "devices": plan["devices"],
            "files": plan["always"],
        }

    @tool
    def set_measures(path: str, measures: list[dict[str, Any]], replace: bool = True) -> dict[str, Any]:
        """Say what the experiment measures. Each measure: {id, label, role: outcome|factor|covariate|check|info,
        column (a recorded column, e.g. resp.rt or a trial-list column), summary: mean|median|sd|min|max|sum|count|
        proportion|first|last|none, trials (optional filter, e.g. "$resp.corr == 1"), loop (only trials of this
        loop, e.g. skip practice), expect ([low, high] plausible range), units}. They are summarised per
        participant and condition in measures.csv after every session, shown live while it runs, and checked
        in the session report. replace=False appends (same id = replaced; without an id, the id is the column
        with _ for ., e.g. resp_rt). Invalid measures (unknown role or summary …) are refused."""
        def op(d: ExperimentDoc) -> Any:
            d.set_measures(measures, replace)
            from .measures import describe as describe_measures
            from .model import Experiment
            return describe_measures(Experiment.from_dict(d.doc, base_dir=ws.path(path).parent))
        return edit(path, op, "measures")

    @tool
    def get_experiment_source(path: str) -> dict[str, Any]:
        """Full YAML source of an experiment (for detailed inspection or a complete rewrite)."""
        p = ws.path(path)
        doc = ExperimentDoc.open(p)
        return {"yaml": dumps(doc.doc), "fingerprint": fingerprint(p)}

    @tool
    def replace_experiment_source(path: str, yaml_text: str) -> dict[str, Any]:
        """Replace the whole experiment with new YAML (validated; the old version is backed up)."""
        _experiment_suffix(path)
        p = ws.path(path, must_exist=False)
        data = loads(yaml_text, "yaml", path)
        doc = ExperimentDoc(data, p)
        save_document(p, doc.doc, label="replaced source")
        return {"ok": True, "outline": doc.outline(), **_issues(doc)}

    @tool
    def edit_experiment(path: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply several edits at once, all-or-nothing. Each operation is {"op": <name>, ...arguments}.
        Ops and their arguments:
          add_routine(rid, description, duration, end_if, add_to_flow, parent, position)
          update_routine(rid, duration, end_if, description) · rename_routine(old, new) · remove_routine(rid)
          duplicate_routine(rid, new)
          add_component(rid, ctype, properties, cid, position) · update_component(rid, cid, set_props, unset, new_id)
          remove_component(rid, cid) · move_component(rid, cid, position)
          insert_flow(item, parent, position, branch) · remove_from_flow(name, occurrence, keep_children)
          move_in_flow(name, position, parent, branch)
          add_loop(lid, children, conditions, order, repeats, max_repeat, stop_if, staircase, parent, position, wrap)
          update_loop(lid, changes) · set_conditions(lid, rows, file, factorial, write_file, overwrite)
          add_branch(condition, then, otherwise, parent, position)
          add_device(dtype, did, options, required, record, markers, calibrate) · update_device(did, options, ...)
          remove_device(did) · update_settings(patch) · set_variables(values, replace) · set_info(name, description)
          add_state_machine(mid, states, start, parent, position, max_steps)
          update_state(mid, state, run, next, max_visits, description, rename_to, make_start) · remove_state(mid, state)
          add_rule(rid, when, do, repeat, name) · remove_rule(rid, index)
        The argument names of the single tools work too (routine, type, id, properties, remove, rename_to, loop,
        workflow, routes, settings), and so do the tool names add_workflow, update_workflow_state, add_routine_rule.
        Example: [{"op":"add_routine","rid":"trial"},{"op":"add_component","rid":"trial","ctype":"text",
                   "properties":{"text":"$word","duration":1}}]"""
        from .editing import apply_operations
        p = ws.path(path)
        doc = ExperimentDoc.open(p)
        snapshot = copy.deepcopy(doc.doc)
        normalized = []
        for i, op in enumerate(operations):
            if not isinstance(op, dict):
                return {"ok": False, "error": f"operation {i}: must be a mapping like {{\"op\": \"add_routine\", "
                                              f"\"rid\": \"trial\"}}", "applied": 0}
            args = dict(op)
            name = OP_ALIASES.get(args.get("op"), args.get("op"))
            args["op"] = name
            for alias, real in ARG_ALIASES.get(name, {}).items():
                if alias in args:
                    if real in args:
                        return {"ok": False, "error": f"operation {i} ({name}): give '{real}' or '{alias}', not both",
                                "applied": 0}
                    args[real] = args.pop(alias)
            normalized.append(args)
        res = apply_operations(doc, normalized)
        if not res["ok"]:
            out = {"ok": False, "error": res["error"], "applied": 0}
            if "allowed" in res:
                out["allowed"] = res["allowed"]
            return out
        if doc.doc == snapshot and not doc._pending_files:
            return {"ok": True, "applied": len(operations), "changes": [],
                    "note": "nothing was changed: the experiment already looks like this", **_issues(doc)}
        doc.save(f"{len(operations)} edits")
        return {"ok": True, "applied": len(operations), "changes": doc.changes,
                "results": res["results"], **_issues(doc)}

    # ================================================================ routines & components
    @tool
    def add_routine(path: str, routine: str, description: str = "", duration: float | str | None = None,
                    end_if: str = "", add_to_flow: bool = True, loop: str = "",
                    position: int | None = None) -> dict[str, Any]:
        """Add a routine (a trial screen, instructions, feedback ...). By default it is also appended to the
        flow (or to `loop` if given). Then add components to it."""
        return edit(path, lambda d: d.add_routine(routine, description, duration, end_if or None, add_to_flow,
                                                  loop or None, position), f"add routine {routine}")

    @tool
    def update_routine(path: str, routine: str, duration: float | str | None = None, end_if: str | None = None,
                       description: str | None = None, rename_to: str = "", clear_duration: bool = False) -> dict[str, Any]:
        """Change a routine's duration cap, end_if expression, description, or name."""
        def op(d: ExperimentDoc) -> None:
            d.update_routine(routine,
                             duration=None if clear_duration else (duration if duration is not None else "__keep__"),
                             end_if=end_if if end_if is not None else "__keep__",
                             description=description if description is not None else "__keep__")
            if rename_to:
                d.rename_routine(routine, rename_to)
        return edit(path, op, f"update routine {routine}")

    @tool
    def remove_routine(path: str, routine: str) -> dict[str, Any]:
        """Delete a routine and every reference to it in the flow."""
        return edit(path, lambda d: d.remove_routine(routine), f"remove routine {routine}")

    @tool
    def add_component(path: str, routine: str, type: str, properties: dict[str, Any] | None = None,
                      id: str = "", position: int | None = None) -> dict[str, Any]:
        """Add a component to a routine. `properties` holds both component properties and timing,
        e.g. type='text', properties={"text": "$word", "color": "$ink", "start": 0.5, "duration": 1,
        "marker": "word_onset"}; type='keyboard', properties={"keys": ["f","j"], "correct": "$answer",
        "end_routine": true}. Later components draw on top."""
        return edit(path, lambda d: d.add_component(routine, type, properties, id or None, position),
                    f"add {type} to {routine}")

    @tool
    @feature("surveys")
    def survey_library() -> dict[str, Any]:
        """Survey building blocks: question types (single, multiple, likert, matrix, slider, rank, constant_sum …),
        named answer scales (agree5, agree7, frequency5 …) and validated questionnaires with scoring
        (consent, demographics, attention_checks, phq9, gad7, k6, pss10, who5, swls, rses, tipi, mini_ipip,
        ehi_sf, nasa_tlx, kss, affect_grid, sus, audit_c, nps, debrief). Use with add_survey."""
        from .survey import QUESTION_TYPES
        from .survey_library import SCALE_TITLES, SCALES, catalogue
        return {"question_types": {k: v["label"] for k, v in QUESTION_TYPES.items()},
                "scales": {k: [f"{v} = {lab}" for v, lab in opts] + [SCALE_TITLES.get(k, "")] for k, opts in SCALES.items()},
                "questionnaires": catalogue(),
                "question_example": {"id": "mood", "type": "likert", "scale": "agree7", "required": True,
                                     "text": "I feel good right now.", "show_if": {"consent": "yes"}}}

    @tool
    @feature("surveys")
    def add_survey(path: str, questions: list[dict[str, Any]], routine: str = "questionnaire", title: str = "",
                   intro: str = "", position: str = "end", scores: dict[str, Any] | None = None,
                   language: str = "") -> dict[str, Any]:
        """Add a questionnaire screen. `questions` mixes library questionnaires ({"instrument": "phq9"}), your own
        questions ({"id": "age", "type": "number", "text": "Age?", "min": 18, "max": 99, "required": true};
        types: text_block, single, dropdown, multiple, likert, matrix, semantic, scale, nps, slider, graphic_slider,
        text, essay, number, date, form, rank, side_by_side, constant_sum, group, hot_spot, heat_map, drill_down,
        highlight, signature, timing, meta_info, file_upload, captcha, autocomplete, tree_test, video_response,
        screen_capture, location, page_break) and display logic ("show_if": {"age": {">=": 18}}).
        `language` (en, de, es, fr, he …) translates buttons and messages; Hebrew (set as the language, or used
        in the questions) lays the page out right to left.
        `position`: "end", "start" or "after:<routine>". Creates the routine if it doesn't exist; if the routine
        already has a survey, the questions are added to it. Questions are checked first: an unknown
        questionnaire or question type is refused and nothing is saved. Answers and scores (e.g. phq9_total,
        phq9_total_band) become data columns."""
        import difflib
        from .survey_library import INSTRUMENTS
        if not (position in ("start", "end") or position.startswith("after:")):
            raise EditError(f"position must be 'start', 'end' or 'after:<routine>', not '{position}'")
        for q in questions:
            ins = q.get("instrument") if isinstance(q, dict) else None
            if ins is not None and ins not in INSTRUMENTS:
                norm = {re.sub(r"[^a-z0-9]", "", k.lower()): k for k in INSTRUMENTS}
                close = norm.get(re.sub(r"[^a-z0-9]", "", str(ins).lower())) or \
                    next(iter(difflib.get_close_matches(str(ins), list(INSTRUMENTS), 1)), None)
                raise EditError(f"unknown questionnaire '{ins}'" + (f" (did you mean '{close}'?)" if close else "") +
                                f"; available: {', '.join(INSTRUMENTS)}. Nothing was saved")

        def op(d: ExperimentDoc) -> None:
            d.add_survey(questions, routine, title, intro, position, scores, language)
        return edit(path, op, f"add survey to {routine}")

    @tool
    def update_component(path: str, routine: str, id: str, properties: dict[str, Any] | None = None,
                         remove: list[str] | None = None, rename_to: str = "") -> dict[str, Any]:
        """Change component properties/timing (null value = remove), remove properties, or rename it (references
        such as $resp.corr in other screens and measures on resp.rt are renamed with it)."""
        return edit(path, lambda d: d.update_component(routine, id, properties, remove, rename_to or None),
                    f"update {routine}.{id}")

    @tool
    def remove_component(path: str, routine: str, id: str) -> dict[str, Any]:
        """Delete a component from a routine."""
        return edit(path, lambda d: d.remove_component(routine, id), f"remove {routine}.{id}")

    @tool
    def move_component(path: str, routine: str, id: str, position: int) -> dict[str, Any]:
        """Change a component's position (= drawing order; 0 is drawn first / at the back)."""
        return edit(path, lambda d: d.move_component(routine, id, position), f"move {routine}.{id}")

    # ================================================================ flow
    @tool
    def add_loop(path: str, loop: str, children: list[str], conditions: Any = None, order: str = "sequential",
                 repeats: int | str = 1, max_repeat: dict[str, Any] | None = None, stop_if: str = "",
                 staircase: dict[str, Any] | None = None, wrap_existing: bool = False, parent: str = "",
                 position: int | None = None) -> dict[str, Any]:
        """Add a loop that repeats `children` (routine names) once per condition row.
        conditions: list of row dicts, a file name ('trials.csv'), or {"factorial": {"color": [...], ...}}.
        order: sequential | random | fullrandom | latin_square | counterbalance.
        max_repeat: e.g. {"color": 2} or {"kind": {"deviant": 1}}.
        staircase: {"variable","start","step","down","up","min","max","reversals","max_trials","correct"}.
        wrap_existing=true moves routines that are already in the flow into the loop."""
        return edit(path, lambda d: d.add_loop(loop, children, conditions, order, repeats, max_repeat,
                                               stop_if or None, staircase, parent or None, position, wrap_existing),
                    f"add loop {loop}")

    @tool
    def update_loop(path: str, loop: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Change loop settings: conditions, order, repeats, max_repeat, stop_if, staircase, select, id (renames the
        loop and its references, e.g. $trials.total and measures limited to that loop)."""
        return edit(path, lambda d: d.update_loop(loop, changes), f"update loop {loop}")

    @tool
    def set_conditions(path: str, loop: str, rows: list[dict[str, Any]] | None = None, file: str = "",
                       factorial: dict[str, list[Any]] | None = None, write_file: bool = False,
                       overwrite: bool = False) -> dict[str, Any]:
        """Set a loop's trial list. rows = [{"word": "RED", "ink": "blue", "answer": "b"}, ...];
        with write_file=true and file='stroop.csv' the rows are saved as a CSV next to the experiment
        (editable in Excel; a file it replaces is backed up and undo puts it back). A file another loop also
        uses is only replaced with overwrite=true. Or reference an existing file, or give a factorial design."""
        return edit(path, lambda d: d.set_conditions(loop, rows, file or None, factorial, write_file, overwrite),
                    f"conditions {loop}")

    @tool
    def add_branch(path: str, condition: str, then: list[str], otherwise: list[str] | None = None,
                   parent: str = "", position: int | None = None) -> dict[str, Any]:
        """Add an if/else to the flow, e.g. condition='$practice.n_correct >= 8', then=['main_block'],
        otherwise=['more_practice']. then/otherwise name routines (run there) or loops/workflows, which are moved
        into the branch from the same level of the flow (`parent`). describe_experiment shows each branch's
        name for modify_flow (if:0, if:1 …)."""
        return edit(path, lambda d: d.add_branch(condition, then, otherwise, parent or None, position), "add branch")

    @tool
    def modify_flow(path: str, action: str, name: str, parent: str = "", position: int | None = None,
                    keep_children: bool = True, branch: str = "then") -> dict[str, Any]:
        """Edit the flow: action='insert' adds routine `name`; 'move' repositions a routine, loop, workflow or
        branch; 'remove' takes it out of the flow (routine definitions stay; what was inside a removed loop,
        workflow or branch stays in its place unless keep_children=false). `parent` is where to put it: a loop
        id, a branch ('if:0' as describe_experiment shows it, or 'if <condition>'; branch='else' for its else
        part) or a workflow state ('workflow.state'); empty = the top level. `position` counts from 0."""
        def op(d: ExperimentDoc) -> None:
            if action == "insert":
                d.insert_flow(name, parent or None, position, branch)
            elif action == "remove":
                d.remove_from_flow(name, keep_children=keep_children)
            elif action == "move":
                d.move_in_flow(name, position if position is not None else 10**6, parent or None, branch)
            else:
                raise EditError("action must be insert, remove or move")
        return edit(path, op, f"flow {action} {name}")

    @tool
    def add_workflow(path: str, workflow: str, states: dict[str, Any], start: str = "", parent: str = "",
                     position: int | None = None) -> dict[str, Any]:
        """Add a state machine (workflow) to the flow for if/else logic between blocks, repeat-until-criterion,
        adaptive paths, screening. states = {"practice": {"run": ["prac_loop_or_routine"], "max_visits": 3,
        "next": [{"if": "$practice.accuracy >= 0.8", "goto": "main"}, {"goto": "practice"}]},
        "main": {"run": ["main_block"], "next": ["end"]}}. Routes are checked in order; one without "if" is the
        default; "end" finishes. "run" lists routine names and loop ids ("trials" or {"loop": "trials"}); routines
        and loops already in the flow (at the level of `parent`) are moved into the state. Loop results usable in
        conditions: $loopid.accuracy, .n_correct, .mean_rt, .total; workflow: $workflow.state, $workflow.visit."""
        return edit(path, lambda d: d.add_state_machine(workflow, states, start or None, parent or None, position),
                    f"add workflow {workflow}")

    @tool
    def update_workflow_state(path: str, workflow: str, state: str, run: list[Any] | None = None,
                              routes: list[Any] | None = None, max_visits: int | None = None, rename_to: str = "",
                              make_start: bool = False, remove: bool = False) -> dict[str, Any]:
        """Add or change one state of a workflow: its contents (`run`), its `routes` ([{"if": ..., "goto": ...,
        "set": {...}}, ...]), max_visits, name, or make it the start state; remove=true deletes it."""
        def op(d: ExperimentDoc) -> None:
            if remove:
                d.remove_state(workflow, state)
            else:
                d.update_state(workflow, state, run, routes, max_visits if max_visits is not None else "__keep__",
                               None, rename_to or None, make_start)
        return edit(path, op, f"workflow {workflow}.{state}")

    @tool
    def add_routine_rule(path: str, routine: str, when: str, do: list[Any], repeat: bool = False,
                         name: str = "") -> dict[str, Any]:
        """Add a "when → do" rule to a routine, checked every frame. when: expression ("$t > 3",
        "$resp.keys == 'q'", "$roi.completed"). do: [{"end_routine": true}, {"start": "hint"}, {"stop": "stim"},
        {"set": {"score": "$score + 1"}}, {"marker": "hint_shown"}, {"goto": "debrief"}]. repeat=true lets it
        fire again each time the condition becomes true."""
        return edit(path, lambda d: d.add_rule(routine, when, do, repeat, name or None), f"rule in {routine}")

    @tool
    @feature("importers")
    def import_experiment(source: str, out_dir: str = "", platform: str = "", name: str = "") -> dict[str, Any]:
        """Import a PsychoPy (.psyexp), E-Prime (generated .ebs3/.ebs2 script, plus List .txt exports next to it),
        OpenSesame (.osexp/.opensesame), jsPsych (.html/.js), Inquisit (.iqx/.exp), Presentation (.sce with its .pcl),
        Psychtoolbox (.m, partial translation of common patterns), PsyToolkit (the .zip from a PsyToolkit account, or its
        script .psy/.txt) or Gorilla (task structure .json and/or spreadsheet
        .csv/.xlsx) experiment from the workspace. platform (psychopy, eprime, opensesame, jspsych, inquisit,
        presentation, psychtoolbox, gorilla, psytoolkit) is detected when left out; name renames the experiment. Importing the same file
        again updates an earlier import nobody changed since; one that was edited is never overwritten (the new one
        goes to <folder>_2). Returns the new EDGE experiment
        path, what was converted, and items that need manual work. Follow with dry_run."""
        from .importers import ImportError_, import_experiment as do_import
        try:
            path, res = do_import(ws.path(source), ws.path(out_dir, must_exist=False) if out_dir else None,
                                  platform or None, name or None)
        except ImportError_ as e:
            raise EditError(str(e)) from None
        doc = ExperimentDoc.open(path)
        return {"ok": True, "path": ws.rel(path), "platform": res.platform, "converted": res.stats,
                "needs_manual_work": [f"{n['where']}: {n['message'][:300]}" for n in res.notes if n["level"] == "unsupported"],
                "approximate": [f"{n['where']}: {n['message'][:200]}" for n in res.notes if n["level"] == "approx"],
                "report": ws.rel(path.parent / "IMPORT_REPORT.md"), "outline": doc.outline(), **_issues(doc)}

    # ================================================================ devices & settings
    @tool
    def add_device(path: str, type: str, id: str = "", options: dict[str, Any] | None = None,
                   required: bool | None = None, calibrate: bool | None = None,
                   markers: bool | None = None) -> dict[str, Any]:
        """Add hardware: tobii, gazepoint, gtec, mindware, lsl_markers, lsl_inlet, ttl_serial, parallel_port,
        or simulators (sim_eyetracker, sim_eeg, sim_physio, mouse_gaze). See list_device_types(type) for options."""
        return edit(path, lambda d: d.add_device(type, id or None, options, required, None, markers, calibrate),
                    f"add device {type}")

    @tool
    def update_device(path: str, id: str, options: dict[str, Any] | None = None, required: bool | None = None,
                      calibrate: bool | None = None, markers: bool | None = None, record: bool | None = None) -> dict[str, Any]:
        """Change a device's options or flags."""
        return edit(path, lambda d: d.update_device(id, options, required=required, calibrate=calibrate,
                                                    markers=markers, record=record), f"update device {id}")

    @tool
    def remove_device(path: str, id: str) -> dict[str, Any]:
        """Remove a device from the experiment."""
        return edit(path, lambda d: d.remove_device(id), f"remove device {id}")

    @tool
    def update_settings(path: str, settings: dict[str, Any] | None = None, variables: dict[str, Any] | None = None,
                        name: str = "", description: str | None = None) -> dict[str, Any]:
        """Change settings (deep-merged; null removes a key), e.g. {"window": {"fullscreen": true,
        "background": "#808080", "units": "deg"}, "data": {"exports": ["csv", "xlsx", "bids"]},
        "markers": {"codes": {"stim": 10}}, "participant": {"participant": "001", "group": "A"}};
        set initial experiment variables; rename or describe the experiment. Sections: window, data, participant,
        markers, timing, seed; units px|norm|height|deg; exports csv|tsv|xlsx|json|jsonl|parquet|mat|sav|rds|rdata|bids. Unknown
        settings and invalid values are refused."""
        def op(d: ExperimentDoc) -> None:
            if settings:
                d.update_settings(settings)
            if variables:
                d.set_variables(variables)
            if name or description is not None:
                d.set_info(name or None, description)
        return edit(path, op, "settings")

    # ================================================================ checking & running
    @tool
    def validate_experiment(path: str) -> dict[str, Any]:
        """Check an experiment for errors and warnings without running it."""
        return _issues(ExperimentDoc.open(ws.path(path)))

    @tool
    def dry_run(path: str, participant: str = "", accuracy: float = 0.9) -> dict[str, Any]:
        """Run the whole experiment headless in seconds: hardware replaced by simulators on drifting clocks,
        a virtual participant responding (ex-Gaussian RTs, given accuracy). Returns the quality verdict,
        timing, per-device sync results, the declared measures (values and checks), the summary table and a
        preview of the trial data. `trials` counts loop trials, like estimate_duration and preflight."""
        from .engine import run_experiment
        from .export import SessionTables, summarize, wide_trials
        from .model import Experiment
        from .participant import VirtualParticipant
        from .report import analyze_session

        p = ws.path(path)
        exp = Experiment.load(p)
        errors = [str(i) for i in exp.validate() if i.level == "error"]
        if errors:
            return {"ok": False, "errors": errors}
        logs: list[str] = []
        summary = run_experiment(exp, dry_run=True, participant={"participant": participant} if participant else None,
                                 data_dir=str(p.parent / "data" / "dry_runs"),
                                 virtual_participant=VirtualParticipant(accuracy=accuracy),
                                 log=lambda *a: logs.append(" ".join(map(str, a))))
        rep = analyze_session(summary["data_dir"])
        st = SessionTables(summary["data_dir"])
        cols, rows = wide_trials(st)
        scols, srows, info = summarize(st)
        t = summary.get("timing", {})
        n_trials = rep.get("trials")
        if n_trials is None:
            n_trials = sum(1 for r in rows if r.get("loop"))
        return {"ok": True, "verdict": rep["verdict"], "data_dir": ws.rel(Path(summary["data_dir"])),
                "session_minutes": round(t.get("frames", 0) / max(t.get("refresh_rate_hz") or 60, 1) / 60, 2),
                "trials": n_trials, "table_rows": len(rows), "errors": summary["errors"],
                "streams": {k: {"samples": v["samples"], "triggers": v.get("triggers")} for k, v in rep["streams"].items()},
                "measures": rep.get("measures"),
                "summary": srows[:20], "summary_detected": info,
                "columns": cols, "first_trials": rows[:5], "log": logs[-10:]}

    @tool
    def run_experiment(path: str, participant: str = "", session: str = "", simulate_devices: bool = False,
                       fields: dict[str, str] | None = None) -> dict[str, Any]:
        """Start a REAL session (opens the experiment window on this computer, uses real hardware unless
        simulate_devices). Only call this when the user explicitly asks to run with a participant."""
        p = ws.path(path)
        cmd = [sys.executable, "-m", "edge", "run", str(p), "--report"]
        if participant:
            cmd += ["-p", participant]
        if session:
            cmd += ["-s", session]
        for k, v in (fields or {}).items():
            cmd += ["-f", f"{k}={v}"]
        if simulate_devices:
            cmd.append("--simulate-devices")
        from datetime import datetime
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", participant or "session")[:40]
        log = p.parent / "data" / f"run_{safe}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.log"   # one per run
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("w") as fh:
            proc = subprocess.Popen(cmd, cwd=str(p.parent), stdout=fh, stderr=subprocess.STDOUT)
        ws.runs[str(proc.pid)] = proc
        ws.run_logs[str(proc.pid)] = log
        return {"ok": True, "pid": proc.pid, "log": ws.rel(log), "note": "check progress with run_status"}

    @tool
    def run_status(pid: int) -> dict[str, Any]:
        """Status and output of a session started with run_experiment."""
        proc = ws.runs.get(str(pid))
        if proc is None:
            known = ", ".join(ws.runs) or "none in this conversation"
            raise EditError(f"no session was started with run id {pid} (runs: {known})")
        log = ws.run_logs.get(str(pid))
        try:
            output = log.read_text(encoding="utf-8", errors="replace")[-4000:] if log else ""
        except OSError:
            output = ""
        return {"running": proc.poll() is None, "returncode": proc.returncode, "log": ws.rel(log) if log else None,
                "output": output}

    # ================================================================ data
    @tool
    def list_sessions(directory: str = ".", include_dry_runs: bool = False) -> dict[str, Any]:
        """List recorded sessions (data folders) with participant, date, trials and status."""
        from .export import SessionTables, find_sessions, timing_row
        out = []
        for root in find_sessions(ws.path(directory), include_dry_runs):
            try:
                st = SessionTables(root)
                row = timing_row(st)
                row["path"] = ws.rel(root)
                row["routine_runs"] = len(st.rows)
                out.append(row)
            except Exception as e:
                out.append({"path": ws.rel(root), "error": str(e)})
        return {"sessions": out}

    @tool
    def analyze_session(session: str, by: list[str] | None = None, rt: str = "", correct: str = "") -> dict[str, Any]:
        """Quality report (frames, gaps, trigger alignment per device), the declared measures with their checks,
        and a per-condition summary (accuracy, RT mean/median/SD on correct trials, outliers removed) for one
        session folder (list_sessions gives their paths).
        Optionally choose grouping factors and the rt/correct columns (e.g. rt='resp.rt')."""
        from .export import SessionTables, find_sessions, summarize
        from .report import analyze_session as quality
        root = ws.path(session)
        if not (root.is_dir() and (root / "session.json").exists()):
            inside = [ws.rel(Path(s)) for s in find_sessions(root if root.is_dir() else root.parent, True)][-5:]
            if root.is_file():
                what = "an experiment file" if root.suffix.lower() in EXPERIMENT_SUFFIXES else "a file"
            else:
                what = "an experiment folder" if any(f.suffix.lower() in EXPERIMENT_SUFFIXES for f in root.iterdir()) \
                    else "a folder"
            raise EditError(f"'{session}' is {what}, not a session folder. Sessions are the folders inside the "
                            f"experiment's data folder (list_sessions shows them)" +
                            (f"; for example: {', '.join(inside)}" if inside else ""))
        st = SessionTables(root)
        cols, rows, info = summarize(st, by=by, rt=rt or None, correct=correct or None)
        rep = quality(root)
        return {"verdict": rep["verdict"], "timing": rep["timing"], "streams": rep["streams"],
                "measures": rep.get("measures"), "summary_columns": cols, "summary": rows, "detected": info}

    @tool
    def export_data(path: str, formats: list[str] | None = None, layout: str = "wide", out: str = "",
                    include_dry_runs: bool = False) -> dict[str, Any]:
        """Export analysis-ready tables. `path` = one session folder or a data folder (all sessions merged).
        formats: csv, tsv, xlsx (sheets: trials, summary, dictionary, events/sessions), json, jsonl, parquet,
        mat, sav (SPSS, with variable and value labels), rds (R data.frame with factors), rdata (R: every table
        in one .RData), bids. layout: wide (one row per trial) or long (one row per routine)."""
        from .export import export_many, export_session, find_sessions
        p = ws.path(path)
        fmts = formats or ["csv", "xlsx"]
        out_dir = ws.path(out, must_exist=False) if out else None
        if (p / "session.json").exists():
            files = export_session(p, fmts, out_dir, layout)
            return {"ok": True, "files": [ws.rel(f) for f in files]}
        if not find_sessions(p, include_dry_runs):
            raise EditError(f"no sessions under {path}")
        res = export_many(p, fmts, out_dir, include_dry_runs, layout=layout)
        res["files"] = [ws.rel(Path(f)) for f in res["files"]]
        return {"ok": True, **res}

    # ================================================================ files, history, tools
    @tool
    def undo(path: str, steps: int = 1) -> dict[str, Any]:
        """Undo the last edit(s) to an experiment by restoring automatic backups (including conditions files
        that an edit replaced)."""
        p = ws.path(path)
        restored, files = [], []
        for _ in range(max(1, steps)):
            try:
                r = undo_edit(p)
            except DocumentError:
                break
            restored.append(r["restored"] or "(only files)")
            files += r["files"]
        if not restored:
            raise EditError("nothing to undo")
        doc = ExperimentDoc.open(p)
        return {"ok": True, "restored": restored, **({"files_restored": files} if files else {}),
                "outline": doc.outline(), **_issues(doc)}

    @tool
    def list_versions(path: str) -> dict[str, Any]:
        """Saved versions (automatic backups) of an experiment, newest first; restore one with restore_version.
        Each version is the experiment as it was just BEFORE the change named in `before_change` (so the
        version before 'imported from eprime' is the earlier import)."""
        return {"versions": [{"id": b["id"], "time": b["time"], "before_change": b["label"] or "(unnamed edit)"}
                             for b in list_backups(ws.path(path))]}

    @tool
    def restore_version(path: str, version_id: str) -> dict[str, Any]:
        """Restore a specific saved version from list_versions: the experiment as it was before that version's
        `before_change` (the current one is backed up first, so this can be undone)."""
        p = ws.path(path)
        restore_backup(p, version_id)
        return {"ok": True, **_issues(ExperimentDoc.open(p))}

    @tool
    def bundle_experiment(path: str, out: str = "") -> dict[str, Any]:
        """Pack an experiment and all files it uses (conditions, images, sounds) into a shareable .edgez file.
        `out`: a file name (.edgez is added if missing) or a folder (ending in /) to put <name>.edgez in."""
        p = ws.path(path)
        target = None
        if out:
            target = ws.path(out, must_exist=False)
            if out.endswith(("/", "\\")) or target.is_dir():
                target = target / f"{p.stem}.edgez"
            elif not target.suffix:
                target = target.with_suffix(".edgez")
            target.parent.mkdir(parents=True, exist_ok=True)
        res = export_bundle(p, target)
        res["bundle"] = ws.rel(Path(res["bundle"]))
        return {"ok": True, **res}

    @tool
    def import_experiment_bundle(bundle: str, directory: str) -> dict[str, Any]:
        """Unpack a .edgez bundle into a workspace directory."""
        import zipfile
        b = ws.path(bundle)
        if b.is_dir() or not zipfile.is_zipfile(b):
            raise EditError(f"'{bundle}' is not an EDGE bundle (.edgez, made with bundle_experiment or `edge bundle`)")
        try:
            p = import_bundle(b, ws.path(directory, must_exist=False))
        except (KeyError, zipfile.BadZipFile):
            raise EditError(f"'{bundle}' is a zip file but not an EDGE bundle (it has no manifest.json or "
                            "experiment.yaml)") from None
        return {"ok": True, "path": ws.rel(p)}

    @tool
    def write_file(path: str, content: str) -> dict[str, Any]:
        """Write a text file in the workspace (e.g. a conditions CSV or instructions text). An existing file is
        backed up first. Not for experiments: use replace_experiment_source (validated, and undo works)."""
        from .storage import _make_backup, atomic_write
        p = ws.path(path, must_exist=False)
        from .builder.server import BLOCKED_UPLOAD_SUFFIXES
        if p.suffix.lower() in BLOCKED_UPLOAD_SUFFIXES or p.name.startswith("."):
            raise EditError("refusing to write executable, script or hidden files")
        if p.suffix.lower() in EXPERIMENT_SUFFIXES:
            def is_experiment(text: str) -> bool:
                try:
                    d = loads(text, "json" if p.suffix.lower() == ".json" else "yaml", path)
                except Exception:
                    return False
                return isinstance(d, dict) and ("routines" in d or "flow" in d)
            if (p.is_file() and is_experiment(p.read_text(encoding="utf-8", errors="replace"))) or is_experiment(content):
                raise EditError(f"'{path}' is an experiment: use replace_experiment_source to rewrite it (it is "
                                "checked, backed up and can be undone), or the editing tools for smaller changes")
        backup = None
        if p.is_file():
            backup = _make_backup(p, "before write_file")
        atomic_write(p, content)
        return {"ok": True, "path": ws.rel(p), "bytes": len(content.encode()),
                **({"previous_version": ws.rel(backup)} if backup else {})}

    @tool
    def scan_hardware(timeout: float = 2.0) -> dict[str, Any]:
        """Find connected hardware and say what it is: USB/serial devices (response boxes, trigger boxes, Arduino …),
        LSL streams (EEG, gaze, markers), Tobii trackers, Gazepoint Control, gamepads, microphones, monitors, LabJack,
        parallel ports. Each item has `what` (the identification), `certainty` (sure / probably / ask: then ask the
        user which of the offers it is), `offers` (ways to add it: a `device` for add_device, an `item` response
        component to add with add_component, or a `setting` for update_settings) and `suggested` (the first device).
        `suggested_additions` lists, per item, the first offer ready to apply."""
        from .scan import scan_all
        found = scan_all(timeout=timeout)
        adds = []
        for section, items in found.items():
            for it in items:
                offers = it.get("offers") or []
                if offers:
                    adds.append({"what": it.get("what"), "certainty": it.get("certainty"), "identity": it.get("identity"),
                                 "add": offers[0] if it.get("certainty") != "ask" else None,
                                 "choices": [o["label"] for o in offers]})
        return {**found, "suggested_additions": adds}

    @tool
    def open_builder(port: int = 8765) -> dict[str, Any]:
        """Start the EDGE visual builder for this workspace and return its URL. Edits made through these
        tools appear live in the builder."""
        if ws.builder_url:
            return {"url": ws.builder_url}
        from http.server import ThreadingHTTPServer
        from .builder.server import BuilderApp, make_handler
        httpd = None
        for candidate in range(port, port + 20):
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", candidate), make_handler(BuilderApp(ws.root)))
                break
            except OSError:
                continue
        if httpd is None:
            raise EditError("no free port for the builder")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        ws.builder_url = f"http://127.0.0.1:{httpd.server_address[1]}/"
        return {"url": ws.builder_url}

    # ================================================================ resources & prompts
    def _doc(name: str) -> str:
        from . import help as hp
        f = hp.docs_dir() / name
        return f.read_text(encoding="utf-8") if f.exists() else f"(documentation {name} not installed)"

    @tool
    def search_help(query: str, limit: int = 6) -> dict[str, Any]:
        """Search EDGE's documentation (guides, cookbook recipes, reference, tutorials). Use it before
        guessing how to do something; then read_help for the full section."""
        from . import help as hp
        return {"results": hp.search(query, limit)}

    @tool
    def read_help(topic: str, section: str = "") -> dict[str, Any]:
        """Read a documentation page (e.g. COOKBOOK, EXPERIMENT_FORMAT, DATA, reference/components) or one
        section of it (the anchor from search_help results)."""
        from . import help as hp
        try:
            text = hp.section_text(topic, section) if section else hp.read_topic(topic)
        except KeyError as e:
            raise EditError(str(e.args[0])) from None
        return {"topic": topic, "markdown": text[:60000]}

    @tool
    @feature("tutorials")
    def list_tutorials() -> dict[str, Any]:
        """Hands-on tutorials (interactive in the builder: `edge tutorial <id>`). Useful when the user wants to learn."""
        from . import help as hp
        from .features import available_tutorials
        return {"tutorials": [{k: t.get(k) for k in ("id", "title", "level", "minutes", "learn")}
                              for t in available_tutorials(hp.tutorials())]}

    @tool
    def list_features() -> dict[str, Any]:
        """Which parts of EDGE are turned on (the assistant, task library, plug and play, experimenter console, eye &
        signal analyses, importers, surveys, tutorials), and whether each was set by default, by the user or by the
        lab. Read-only: the user changes them in the builder (⋯ › Preferences › Features) or with `edge features`."""
        from . import features
        return {"features": features.all_features()}

    @mcp.resource("edge://docs/{name}", mime_type="text/markdown")
    def any_doc(name: str) -> str:
        """Any documentation page by name (README, GETTING_STARTED, COOKBOOK, FAQ, BUILDER_GUIDE ...)."""
        from . import help as hp
        return hp.read_topic(name)

    @mcp.resource("edge://docs/experiment-format", mime_type="text/markdown")
    def doc_format() -> str:
        """Full reference of the EDGE experiment format."""
        return _doc("EXPERIMENT_FORMAT.md")

    @mcp.resource("edge://docs/devices", mime_type="text/markdown")
    def doc_devices() -> str:
        """Hardware drivers and synchronization."""
        return _doc("DEVICES.md")

    @mcp.resource("edge://docs/data", mime_type="text/markdown")
    def doc_data() -> str:
        """Data files, tables and exports."""
        return _doc("DATA.md")

    @mcp.resource("edge://templates/{name}", mime_type="application/yaml")
    def template_resource(name: str) -> str:
        """A starter experiment as YAML."""
        from .templates import TEMPLATES
        return dumps(TEMPLATES[name])

    @mcp.prompt()
    def design_experiment(paradigm: str, hardware: str = "none", path: str = "experiment.yaml") -> str:
        """Design and build a complete experiment from a description."""
        return (f"Build an EDGE experiment at '{path}' for this paradigm: {paradigm}.\n"
                f"Hardware: {hardware}.\n"
                "Steps: create_experiment; add devices; add routines (instructions, trial, feedback, end) with "
                "components and precise timing; put trials in a loop with a conditions table (write it as a CSV "
                "with set_conditions write_file=true); add markers on stimulus onsets; set data exports; "
                "validate; dry_run and check the verdict and the summary table; report the design to me "
                "(flow, timing per trial, number of trials, estimated duration).")

    @mcp.prompt()
    def prepare_for_data_collection(path: str) -> str:
        """Checklist before running real participants."""
        return (f"Review '{path}' for real data collection: describe_experiment and validate_experiment; "
                "check_system on the lab computer (battery, USB suspend, display driver, monitors, serial latency); "
                "check fullscreen, monitor/units, devices required/calibrate flags, LSL wait_for_consumers, "
                "marker codes and TTL collisions, response timeouts, counterbalancing, data exports; "
                "dry_run twice with different participant ids and compare trial orders; list concrete fixes.")

    @mcp.prompt()
    def analyze_my_data(directory: str = "data") -> str:
        """Analyze collected sessions."""
        return (f"List the sessions in '{directory}', run analyze_session on each to check data quality, "
                "then export_data for the whole folder as csv and xlsx and summarize accuracy and RTs per "
                "condition across participants, flagging sessions with quality problems.")

    _strict_arguments(mcp)
    _failures_are_errors(mcp)
    mcp.workspace = ws  # type: ignore[attr-defined]  # for tests
    return mcp


def main(root: str = ".", transport: str = "stdio") -> None:
    server = create_server(root)
    print(f"EDGE {__version__} MCP server, workspace {Path(root).resolve()}", file=sys.stderr)
    server.run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":  # pragma: no cover
    main(*(sys.argv[1:2] or ["."]))
