"""Features that can be turned on and off (⋯ › Preferences › Features in the builder, ``edge features``).

Every switchable part of EDGE is listed in :data:`FEATURES` with a title, one sentence in researcher words and its
default. Everything is on by default except the experiment assistant (it can send your experiment to an AI
service, so a lab turns it on deliberately).

Where the choice is kept:

* ``features.json`` in the user's configuration folder (the same folder as the assistant settings,
  :func:`edge.assistant.config.config_dir`, which honours ``EDGE_CONFIG_DIR``): ``{"assistant": true, ...}``.
  Only the features someone changed are written; the rest follow the defaults.
* ``EDGE_FEATURES`` in the environment, for a lab or IT department: ``EDGE_FEATURES="assistant=off,plug_and_play=on"``.
  It wins over the file, and the builder shows those rows as "set by your lab" (they can't be changed there).

Turning a feature off is enforced, not only hidden: its builder endpoints answer 403 with
``{"error": ..., "feature": id}`` (:func:`refusal`), its commands and MCP tools say it is turned off.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENV = "EDGE_FEATURES"
FILE = "features.json"


@dataclass(frozen=True)
class Feature:
    id: str
    title: str
    description: str
    default: bool = True


FEATURES: dict[str, Feature] = {f.id: f for f in (
    Feature("assistant", "Experiment assistant (AI)",
            "Change experiments by describing them in plain words; it sends your experiment to the AI service "
            "you choose.", False),
    Feature("task_library", "Task library",
            "Ready-made, cited tasks (Stroop, n-back, flanker, …) you can copy and adapt."),
    Feature("defense_adaptations", "Operational adaptations in the library",
            "Versions of library tasks with operational display themes (command and control, UAV, …)."),
    Feature("plug_and_play", "Detect hardware when it is plugged in",
            "EDGE watches for response pads, eye trackers and other devices being plugged in and offers to add them."),
    Feature("study_day", "Experimenter console",
            "Participant queue, session notes and pause or stop during a study day."),
    Feature("analysis", "Eye & signal analyses on the Data page",
            "Fixations, areas of interest and epochs from recorded sessions, on the Data page."),
    Feature("importers", "Import from other software",
            "Bring in experiments from PsychoPy, E-Prime, OpenSesame, jsPsych, Inquisit, Presentation, "
            "Psychtoolbox, Gorilla and PsyToolkit."),
    Feature("surveys", "Surveys",
            "The survey editor and the questionnaire library (validated scales such as PHQ-9 or NASA-TLX)."),
    Feature("tutorials", "Interactive tutorials",
            "Step-by-step lessons that guide you through building and running an experiment."),
    Feature("cameras", "Cameras (video)",
            "Film participants with webcams, USB or network cameras in sync with the experiment, and in Try it with "
            "the browser's camera; video of participants is personal data."),
)}


class FeatureError(ValueError):
    """An unknown feature, or one the lab has set."""


def _config_dir() -> Path:
    from .assistant.config import config_dir     # the same folder as the assistant settings (EDGE_CONFIG_DIR)
    return config_dir()


def path() -> Path:
    return _config_dir() / FILE


def _parse_env(text: str | None) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for part in (text or "").replace(";", ",").split(","):
        if not part.strip() or "=" not in part:
            continue
        k, _, v = part.partition("=")
        k, v = k.strip().lower().replace("-", "_"), v.strip().lower()
        if k in FEATURES and v in ("on", "off", "1", "0", "true", "false", "yes", "no", "enabled", "disabled"):
            out[k] = v in ("on", "1", "true", "yes", "enabled")
    return out


def lab_settings() -> dict[str, bool]:
    """What the lab set in ``EDGE_FEATURES`` (unknown names and values are ignored)."""
    return _parse_env(os.environ.get(ENV))


def _read_file() -> dict[str, bool]:
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if k in FEATURES and isinstance(v, bool)}


def _state(fid: str, user: dict[str, bool], lab: dict[str, bool]) -> tuple[bool, str]:
    if fid in lab:
        return lab[fid], "lab"
    if fid in user:
        return user[fid], "user"
    return FEATURES[fid].default, "default"


def _check(fid: str) -> str:
    if fid not in FEATURES:
        raise FeatureError(f"there is no feature called '{fid}' (features: {', '.join(FEATURES)})")
    return fid


def enabled(fid: str) -> bool:
    """Whether the feature is on (lab setting, else the user's choice, else the default)."""
    return _state(_check(fid), _read_file(), lab_settings())[0]


def all_features() -> list[dict[str, Any]]:
    """Every feature with ``enabled``, ``source`` (default / user / lab) and ``locked``."""
    user, lab = _read_file(), lab_settings()
    out = []
    for f in FEATURES.values():
        on, src = _state(f.id, user, lab)
        out.append({"id": f.id, "title": f.title, "description": f.description, "default": f.default,
                    "enabled": on, "source": src, "locked": src == "lab"})
    return out


def states() -> dict[str, bool]:
    return {f["id"]: f["enabled"] for f in all_features()}


def set_feature(fid: str, on: bool) -> dict[str, Any]:
    """Turn a feature on or off in ``features.json``; returns its new row. A lab-set feature can't be changed."""
    _check(fid)
    if not isinstance(on, bool):
        raise FeatureError("say on (true) or off (false)")
    lab = lab_settings()
    if fid in lab:
        raise FeatureError(f"'{FEATURES[fid].title}' is set by your lab (the {ENV} setting on this computer) "
                           f"and can't be changed here")
    user = _read_file()
    if on == FEATURES[fid].default:
        user.pop(fid, None)
    else:
        user[fid] = on
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".features-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(user, f, indent=1, sort_keys=True)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return next(r for r in all_features() if r["id"] == fid)


def message(fid: str) -> str:
    """'The … is turned off. Turn it on in ⋯ › Preferences › Features.'"""
    name = "The experiment assistant" if fid == "assistant" else FEATURES[fid].title
    return f"{name} is turned off. Turn it on in ⋯ › Preferences › Features."


def refusal(fid: str) -> dict[str, Any]:
    """The JSON body of a 403 for a turned-off feature."""
    return {"error": message(fid), "feature": fid}


def cli_message(fid: str) -> str:
    return f"{message(fid)[:-1]}, or with: edge features enable {fid}"


def tool_refusal(fid: str) -> dict[str, Any]:
    """An MCP tool's answer for a turned-off feature."""
    return {"ok": False, "error": cli_message(fid), "feature": fid}


def tutorial_needs(t: dict[str, Any]) -> str | None:
    """The turned-off feature a tutorial needs (its ``requires:``), or None."""
    req = t.get("requires") or []
    for fid in [req] if isinstance(req, str) else req:
        if fid in FEATURES and not enabled(fid):
            return fid
    return None


def available_tutorials(tutorials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tutorials whose features are on (none with tutorials turned off; the assistant one only with it)."""
    if not enabled("tutorials"):
        return []
    return [t for t in tutorials if not tutorial_needs(t)]


# ---------------------------------------------------------------- where each feature is reachable in the builder
# (path prefix or exact path, method or None for both) -> feature; checked after the request guard.
ROUTES: list[tuple[str, str | None, str]] = [
    ("/api/assistant/", None, "assistant"),
    ("/api/studyday/", None, "study_day"),
    ("/api/library/", "POST", "task_library"),
    ("/api/analysis_info", "GET", "analysis"),
    ("/api/analyze", "POST", "analysis"),
    ("/api/survey/", "POST", "surveys"),
    ("/api/help/tutorials", "GET", "tutorials"),
    ("/api/help/tutorial", "GET", "tutorials"),
    ("/api/play/video", "POST", "cameras"),
    ("/api/run_camera", "GET", "cameras"),
]


def route_feature(method: str, url_path: str) -> str | None:
    """The turned-off feature this request belongs to, or None (the request may go ahead)."""
    for prefix, m, fid in ROUTES:
        if m not in (None, method):
            continue
        if url_path == prefix or (prefix.endswith("/") and url_path.startswith(prefix)):
            if not enabled(fid):
                return fid
    return None
