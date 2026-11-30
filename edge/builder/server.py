"""Local web server for the visual builder (``edge builder``).

Standard library only. Serves the single-page app from ``static/`` and a small
JSON API. It binds to localhost by default; it reads and writes experiment
files only inside the directory it was started in.
"""

from __future__ import annotations

import copy
import json
import mimetypes
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from .. import storage

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
# files that must never be written into the experiments folder by the browser (python -m edge would import them)
BLOCKED_UPLOAD_SUFFIXES = {".py", ".pyw", ".pyc", ".pth", ".sh", ".bat", ".cmd", ".ps1", ".exe", ".dll", ".so",
                           ".dylib", ".vbs", ".scr", ".desktop", ".command", ".app", ".lnk"}
ACTIVE_CONTENT = {"text/html", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/xml"}
MAX_JSON_BODY = 50 * 1024 * 1024
VIDEO_UPLOAD_LIMIT = 500 * 1024 * 1024     # a Try-it camera recording (WebM from the browser)
AUDIO_UPLOAD_LIMIT = 100 * 1024 * 1024     # a Try-it recording (10 min of 44.1 kHz stereo is 106 MB; screens are shorter)


def looks_like_experiment(d: Any) -> bool:
    """An EDGE document: routines is a mapping of screens and flow a list (BIDS sidecars and other JSON files
    that happen to have a "routines" or "flow" key are not)."""
    if not isinstance(d, dict):
        return False
    routines, flow = d.get("routines"), d.get("flow")
    return (routines is None or (isinstance(routines, dict) and all(isinstance(r, dict) or r is None
                                                                      for r in routines.values()))) \
        and (flow is None or isinstance(flow, list))


_EDGE_KEYS = re.compile(r"(?m)^(?:routines|flow|edge_format)\s*:|^\s*\"(?:routines|flow|edge_format)\"\s*:")


def looks_like_edge_text(text: str) -> bool:
    """The text of an EDGE experiment, even one with a mistake that stops it from being read: it has the
    top-level ``routines:``, ``flow:`` or ``edge_format:`` of one."""
    return bool(_EDGE_KEYS.search(text or ""))


IMPORT_ORDER = {"psychopy": 0, "eprime": 1, "opensesame": 2, "inquisit": 3, "presentation": 4, "psychtoolbox": 5,
                "gorilla": 6, "psytoolkit": 7, "jspsych": 8}
_ASSET_REF = re.compile(r"""["'(]\s*((?:\./)?[\w\- .]+(?:/[\w\- .]+)+\.(?:png|jpe?g|gif|bmp|svg|webp|tiff?|wav|mp3|ogg|flac|"""
                        r"""m4a|aiff?|mp4|webm|mov|avi|csv|tsv|xlsx|txt))\s*["')]""", re.I)


def import_candidates(folder: Path) -> list[Path]:
    """The experiment files in an uploaded folder, the most specific first (see BuilderApp.import_source)."""
    from ..importers import SUPPORTED_EXTENSIONS, _recognize
    found = []
    for f in sorted(folder.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in SUPPORTED_EXTENSIONS \
                or f.stat().st_size > (500 if f.suffix.lower() == ".zip" else 20) * 1024 * 1024:   # a zip holds the pictures too
            continue
        try:
            platform = _recognize(f)
        except Exception:
            platform = None
        if platform:
            found.append((IMPORT_ORDER.get(platform, 9), f.suffix.lower() == ".js", len(f.relative_to(folder).parts), f))
    return [f for *_, f in sorted(found, key=lambda x: x[:3])]


def place_flat_assets(folder: Path) -> list[str]:
    """Files chosen one by one arrive side by side, although the experiment names them in sub-folders
    ("img/blue.png"). Put a copy where the experiment looks for it, when exactly one uploaded file has that name."""
    import shutil
    files = [f for f in folder.rglob("*") if f.is_file()]
    by_name: dict[str, list[Path]] = {}
    for f in files:
        by_name.setdefault(f.name.lower(), []).append(f)
    placed = []
    for f in files:
        if f.suffix.lower() not in (".html", ".htm", ".js", ".psyexp", ".osexp", ".opensesame", ".ebs", ".ebs2",
                                    ".ebs3", ".csv", ".tsv", ".txt", ".json", ".iqx", ".exp", ".sce", ".pcl", ".tem",
                                    ".m") or f.stat().st_size > 5 * 1024 * 1024:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for ref in set(_ASSET_REF.findall(text)):
            rel = ref[2:] if ref.startswith("./") else ref
            target = (f.parent / rel).resolve()
            hits = by_name.get(Path(rel).name.lower(), [])
            if target.exists() or len(hits) != 1 or folder.resolve() not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(hits[0], target)
            placed.append(rel)
    return placed


def rename_in(doc: dict[str, Any], kind: str, old: str, new: str, routine: str | None = None) -> dict[str, Any]:
    """Rename an item (component) or a trial list (loop) the way MCP does: formulas that use it ($resp.corr,
    $trials.accuracy), measures, start-after / target / clickable, rule actions and summary settings follow."""
    from ..editing import EditError, ExperimentDoc
    d = ExperimentDoc(doc)
    try:
        if kind == "component":
            if not routine:
                raise BadRequest("the request needs 'routine'")
            d.update_component(routine, old, new_id=new)
        elif kind == "loop":
            d.update_loop(old, {"id": new})
        else:
            raise BadRequest("kind must be 'component' or 'loop'")
    except EditError as e:
        raise BadRequest(str(e)) from e
    return {"experiment": d.doc, "changes": d.changes}


GAZE_DEVICES = ("tobii", "gazepoint", "sim_eyetracker")


def mouse_is_gaze(doc: Any) -> Any:
    """For Try it: eye trackers are simulated, and the simulated gaze follows the mouse (unless the experiment
    says otherwise), so a fixation check or a gaze area can be passed on purpose."""
    if not isinstance(doc, dict) or not isinstance(doc.get("devices"), list):
        return doc
    import copy
    doc = copy.deepcopy(doc)
    for d in doc["devices"]:
        if isinstance(d, dict) and d.get("type") in GAZE_DEVICES:
            opts = d.get("options") if isinstance(d.get("options"), dict) else {}
            d["options"] = {**opts, "follow_mouse": opts.get("follow_mouse", True)}
    return doc


class AlreadyExists(storage.ConflictError):
    """Saving under a new name that another experiment already has (answered 409, like a conflict)."""

    def __init__(self, message: str):
        RuntimeError.__init__(self, message)


class BadRequest(ValueError):
    """The request is not something the builder can act on (wrong or missing fields)."""


class Query(dict):
    """The parsed ?a=b query: a field the endpoint needs but the request lacks is a BadRequest naming it
    (so a KeyError raised deeper down is never mistaken for a missing field)."""

    def __missing__(self, key: str) -> Any:
        raise BadRequest(f"the request needs ?{key}=…")


PAGE_PREFIX = "/api/page/"     # /api/page/<key>/<path>: a file by path, so a page's relative links stay in its folder


def request_allowed(headers: Any, method: str, path: str = "", page_key: str = "") -> str | None:
    """Why a request must be refused, or None.

    The builder listens on 127.0.0.1 only, but a web page in the same browser can still send requests to it
    (CSRF) or, with DNS rebinding, read its answers. So: the Host header must name this computer, and a
    browser request that changes anything must come from the builder's own page (Origin / Sec-Fetch-Site).
    Non-browser clients (tests, scripts, the MCP server) send neither header and are allowed.

    One exception: a page of the experiment, shown sandboxed (no origin) from ``/api/page/<key>/…``, loads its
    own stylesheets, scripts and pictures from there too. The browser labels those reads cross-site (and sends
    no Referer), so they are allowed by the key in the path: a random key of this builder process that only the
    builder's own page can read (from ``/api/files``), never another site. Only GETs of files, read-only."""
    host = (headers.get("Host") or "").strip().lower()
    hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 or host.startswith("[") and "]:" in host else host
    if hostname.startswith("[") and hostname.endswith("]"):
        hostname = hostname[1:-1]
    if hostname and hostname not in LOCAL_HOSTS and hostname.rstrip("]") not in LOCAL_HOSTS:
        return f"refused: requests must come from this computer (Host: {host})"
    origin = (headers.get("Origin") or "").strip().lower()
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if origin and origin != "null":
        scheme = origin.split("://", 1)[0] if "://" in origin else ""
        o_host = origin.split("://", 1)[-1].split("/", 1)[0]
        o_name, _, o_port = o_host.rpartition(":") if o_host.count(":") == 1 or "]:" in o_host else (o_host, "", "")
        h_port = host.rpartition(":")[2] if host.count(":") == 1 or "]:" in host else ""
        # an Origin without a port means the scheme's default (http://127.0.0.1 is port 80): a page served by
        # another program on this computer is still another site
        o_port = o_port or {"http": "80", "https": "443"}.get(scheme, "")
        h_port = h_port or "80"
        if o_name.strip("[]") not in LOCAL_HOSTS or o_port != h_port:
            return f"refused: cross-site request from {origin}"     # another site, or another local program's page
    elif origin == "null" and method != "GET":
        return "refused: request from an opaque origin"
    if site and site not in ("same-origin", "none") and method != "GET":
        return f"refused: cross-site request ({site})"
    if site and site not in ("same-origin", "none", "same-site") and method == "GET" and not origin:
        if page_key and path.startswith(f"{PAGE_PREFIX}{page_key}/"):
            return None
        return f"refused: cross-site request ({site})"
    return None

ASSETS = Path(__file__).resolve().parent.parent / "assets"
ASSET_KINDS = {
    "image": (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".tif", ".tiff"),
    "audio": (".wav", ".mp3", ".ogg", ".flac", ".aiff", ".aif", ".m4a"),
    "html": (".html", ".htm"),
    "data": (".csv", ".tsv", ".xlsx", ".json", ".txt"),
    "video": (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".mpg", ".mpeg", ".wmv", ".ogv"),
}
ASSET_FOLDERS = {"image": "images", "audio": "sounds", "html": "pages", "data": "conditions", "video": "videos"}


def schema() -> dict[str, Any]:
    from ..components import component_registry
    from ..devices import device_registry
    from ..devices.menu import add_device_menu
    from ..model import DEFAULT_SETTINGS, LOOP_ORDERS
    from ..templates import public_templates

    from ..diagnostics import _outputs_of
    comps = {k: v.describe() for k, v in component_registry().items()}
    for k, d in comps.items():      # results every component of this type has (resp.cor is a typo): [] when they vary
        d["known_outputs"] = _outputs_of(k)
    return {
        "components": comps,
        "devices": {k: v.describe() for k, v in device_registry().items()},
        "device_menu": add_device_menu(),          # Build › Devices › Add device (feature switches applied)
        "loop_orders": list(LOOP_ORDERS),
        "templates": {k: {"name": v["name"], "description": v.get("description", "")} for k, v in public_templates().items()},
        "import_extensions": [".psyexp", ".ebs3", ".ebs2", ".ebs", ".es3", ".es2", ".es", ".osexp", ".opensesame", ".html",
                              ".htm", ".js", ".iqx", ".exp", ".sce", ".pcl", ".m", ".json", ".csv", ".xlsx", ".psy", ".zip", ".txt", ".edgez"],
        "default_settings": DEFAULT_SETTINGS,
        "survey": survey_schema(),
    }


def survey_schema() -> dict[str, Any]:
    from ..survey import QUESTION_TYPES
    from ..survey_library import SCALE_TITLES, SCALES, catalogue
    return {"question_types": QUESTION_TYPES,
            "scales": {k: {"title": SCALE_TITLES.get(k, k), "options": [{"value": v, "label": lab} for v, lab in opts]}
                       for k, opts in SCALES.items()},
            "library": catalogue()}


class BuilderApp:
    def __init__(self, root: Path):
        from ..play import PlayManager
        self.root = root.resolve()
        self.runs: dict[str, Any] = {}
        self.play = PlayManager(self.root)
        self.assistant: Any = None            # edge.assistant.jobs.AssistantService, created on first use
        import secrets
        self.page_key = secrets.token_urlsafe(18)  # in /api/page/<key>/… (see request_allowed)

    def safe_path(self, rel: str) -> Path:
        if not isinstance(rel, str) or "\0" in rel or len(rel) > 4096:
            raise BadRequest("that file name can't be used")
        p = (self.root / rel).resolve()
        if self.root not in p.parents and p != self.root:
            raise PermissionError("path outside the builder directory")
        return p

    # --------------------------------------------------------------- API
    def list_files(self, status: bool = False, unreadable: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """The experiments in the builder's folder. ``unreadable``: a list that receives the EDGE files that can't
        be read (a YAML mistake): {"path", "name", "error", "line", "column", "problem"}, so Home can offer to fix
        them instead of leaving them out without a word."""
        out = []
        for p in sorted(self.root.rglob("*")):
            parts = p.relative_to(self.root).parts
            # exports/ holds BIDS sidecars (.json files describing a "routines" column), never experiments
            if p.suffix.lower() in (".yaml", ".yml", ".json") and "data" not in parts[:-1] \
                    and "exports" not in parts[:-1] \
                    and not (p.parent / "session.json").exists() \
                    and not any(part.startswith(".") for part in parts):
                try:
                    text = p.read_text(encoding="utf-8-sig")
                    d = storage.loads(text, storage.fmt_of(p), str(p))
                except storage.DocumentError as e:
                    if unreadable is not None and looks_like_edge_text(text):
                        rel = str(p.relative_to(self.root))
                        unreadable.append({"path": rel, "name": p.stem, "line": e.line, "column": e.column,
                                           "problem": e.problem or str(e).replace(str(p), rel),
                                           "error": str(e).replace(str(p), rel)})
                    continue
                except Exception:
                    continue
                if not looks_like_experiment(d):
                    continue
                if "routines" in d or "flow" in d:
                    row: dict[str, Any] = {"path": str(p.relative_to(self.root)), "name": d.get("name", p.stem)}
                    if status:
                        row.update(self.file_status(p, d))
                    out.append(row)
        return out

    def file_status(self, p: Path, d: dict[str, Any]) -> dict[str, Any]:
        """When it was changed, how many sessions it has (real / test runs), the last session, locked or not."""
        from datetime import datetime
        from ..reproduce import lock_path
        out: dict[str, Any] = {"modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                               "sessions": {"real": 0, "test": 0}, "last_session": None,
                               "locked": lock_path(p).exists()}
        data_dir = (d.get("settings") or {}).get("data", {}) if isinstance(d.get("settings"), dict) else {}
        rel = data_dir.get("dir", "data") if isinstance(data_dir, dict) else "data"
        root = (p.parent / (rel if isinstance(rel, str) and rel else "data")).resolve()
        if self.root not in root.parents or not root.is_dir():
            return out
        last = 0.0
        name = d.get("name", p.stem)
        for sj in root.rglob("session.json"):
            try:
                info = json.loads(sj.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(info, dict) or info.get("experiment") not in (None, name):
                continue
            test = bool(info.get("dry_run")) or "dry_runs" in sj.parts
            out["sessions"]["test" if test else "real"] += 1
            if not test:
                last = max(last, sj.stat().st_mtime)
        if last:
            out["last_session"] = datetime.fromtimestamp(last).isoformat(timespec="seconds")
        return out

    def list_assets(self, exp_rel: str | None, kind: str) -> dict[str, Any]:
        """Pictures, sounds or pages in the experiment's folder, as paths relative to the experiment."""
        exts = ASSET_KINDS.get(kind)
        if exts is None:
            raise ValueError(f"unknown asset kind '{kind}'")
        base = self.safe_path(exp_rel).parent if exp_rel else self.root
        from ..assistant.attachments import data_roots, is_data_path
        # participant data (data/, the experiment's settings.data.dir, session folders) is never offered as a
        # trial list or picture
        roots = data_roots(base, exp_file=self.safe_path(exp_rel) if exp_rel else None) if base.is_dir() else []
        seen: dict[Path, bool] = {}
        out = []
        for p in sorted(base.rglob("*")):
            parts = p.relative_to(base).parts
            if p.suffix.lower() not in exts or not p.is_file() or "data" in parts[:-1] \
                    or any(x.startswith(".") or x in ("node_modules", "__pycache__") for x in parts) \
                    or is_data_path(base, p, roots, seen):
                continue
            out.append({"path": "/".join(parts), "folder": "/".join(parts[:-1]), "size": p.stat().st_size})
            if len(out) >= 2000:
                break
        return {"assets": out, "folder": ASSET_FOLDERS[kind]}

    def load(self, rel: str) -> dict[str, Any]:
        p = self.safe_path(rel)
        try:
            loaded = storage.load_document(p)
        except (AttributeError, TypeError) as e:   # e.g. a BIDS sidecar: JSON, but routines/flow of another shape
            raise storage.DocumentError(f"{rel} isn't an EDGE experiment (its routines or flow have another shape)") from e
        if loaded.doc is not None and not looks_like_experiment(loaded.doc):
            raise storage.DocumentError(f"{rel} isn't an EDGE experiment (its routines or flow have another shape)")
        return {"experiment": loaded.doc, "fingerprint": loaded.fingerprint, "migrations": loaded.migrations}

    SOURCE_TEXT_LIMIT = 5 * 1024 * 1024

    def _source_file(self, rel: str) -> Path:
        p = self.safe_path(rel)
        if p.suffix.lower() not in (".yaml", ".yml", ".json") or not p.is_file():
            raise BadRequest("only an experiment file (.yaml, .yml or .json) can be opened as text here")
        if any(part.startswith(".") for part in p.relative_to(self.root).parts):
            raise PermissionError("that file can't be opened here")
        if p.stat().st_size > self.SOURCE_TEXT_LIMIT:
            raise BadRequest("this file is too large to open as text here: open it in a text editor")
        return p

    def source_text(self, rel: str) -> dict[str, Any]:
        """The text of an experiment file, and why it can't be read (to fix it in the builder's text editor)."""
        p = self._source_file(rel)
        text = p.read_bytes().decode("utf-8-sig", "replace")
        out: dict[str, Any] = {"path": rel, "text": text, "ok": True}
        try:
            storage.loads(text, storage.fmt_of(p), rel)
        except storage.DocumentError as e:
            out.update(ok=False, mistake=str(e), line=e.line, column=e.column, problem=e.problem)
        return out

    def save_source_text(self, rel: str, text: str) -> dict[str, Any]:
        """Write the fixed text back (the previous text is kept in History) and say whether it can be read now."""
        p = self._source_file(rel)
        if len(text.encode("utf-8")) > self.SOURCE_TEXT_LIMIT:
            raise BadRequest("the text is too large")
        old = p.read_bytes()
        if old.decode("utf-8-sig", "replace") != text:
            storage._make_backup(p, "before fixing the text")
            storage.atomic_write(p, text)
        out: dict[str, Any] = {"path": rel, "ok": True, "fingerprint": storage.fingerprint(p)}
        try:
            storage.loads(text, storage.fmt_of(p), rel)
        except storage.DocumentError as e:
            out.update(ok=False, mistake=str(e), line=e.line, column=e.column, problem=e.problem)
        return out

    def save(self, rel: str, data: dict[str, Any], expected: str | None, force: bool,
             label: str | None = None, new: bool = False, copy_from: str | None = None,
             auto: bool = False) -> dict[str, Any]:
        p = self.safe_path(rel)
        if new and not force and p.exists():     # "Save as" a name that is taken: never replace the other file silently
            raise AlreadyExists(f"{rel} already exists: choose another name")
        label = " ".join(str(label or "").split())[:60] or "builder"
        copied: dict[str, list[str]] = {"copied": [], "missing": []}
        if copy_from:           # Save a copy: the files it uses go with it, before the copy is validated in its folder
            copied = self.copy_files(data, self.safe_path(copy_from).parent, p.parent)
        fp = storage.save_document(p, data, expected_fingerprint=None if force or not expected else expected,
                                   label=label, auto=auto)
        return {"saved": str(p.relative_to(self.root)), "fingerprint": fp, **(copied if copy_from else {})}

    def copy_files(self, data: dict[str, Any], src: Path, dst: Path) -> dict[str, list[str]]:
        """Copy every file the experiment uses (trial lists, pictures, sounds, web pages and their assets: the same
        walk as `edge bundle`) from its folder into the copy's folder. Participant data is not copied.
        → {"copied": [...], "missing": [...]} (relative paths; missing: not found, or outside the folder)."""
        import shutil
        out: dict[str, list[str]] = {"copied": [], "missing": []}
        src, dst = src.resolve(), dst.resolve()
        if src == dst:
            return out
        try:
            refs = storage.referenced_files(data, src)
        except Exception:
            refs = set()
        for ref in sorted(refs):
            a = (src / ref).resolve()
            b = (dst / ref).resolve()
            if src not in a.parents or dst not in b.parents or self.root not in b.parents or not a.is_file():
                out["missing"].append(ref)
                continue
            if not b.exists():
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(a, b)
            out["copied"].append(ref)
        return out

    # --------------------------------------------------------------- import
    def import_source(self, source: str, out: str | None = None, main: str | None = None) -> dict[str, Any]:
        """Import an experiment from another platform, or open a .edgez bundle.

        ``source`` is a file, or the folder the builder uploaded the chosen files into (keeping their sub-folders
        when a folder was chosen or dropped). In a folder the experiment file is found by what it is, not by the
        order of the files: PsychoPy, E-Prime, OpenSesame, Inquisit, Presentation, Psychtoolbox, Gorilla, PsyToolkit, then jsPsych
        (an HTML page that only loads its timeline from a script is imported from that script). ``main``, the file
        the researcher chose (relative to the folder), is tried first."""
        from ..importers import ImportError_, import_experiment
        src = self.safe_path(source)
        dest = self.safe_path(out) if out else None
        if src.is_file() and src.suffix.lower() == ".edgez":
            return self.open_bundle(src)
        edge_file = self.edge_file_in(src, main)
        if edge_file is not None:
            return self.adopt_edge_file(src, edge_file, dest)
        if src.is_dir():
            bundles = sorted(src.rglob("*.edgez"))
            if bundles:
                return self.open_bundle(bundles[0])
            place_flat_assets(src)
            candidates = import_candidates(src)
            if main:        # the file the researcher chose: first, even when an earlier upload left others here
                from ..importers.base import inside
                chosen = inside(src, main)
                if chosen is not None and chosen in [c.resolve() for c in candidates]:
                    candidates.sort(key=lambda c: c.resolve() != chosen)
            if not candidates:
                closed = sorted(f for f in src.rglob("*") if f.suffix.lower() in (".es3", ".es2", ".es"))
                if closed:      # the importer explains how to get a script E-Prime can generate
                    import_experiment(closed[0], dest)
                raise ImportError_("None of these files is a PsychoPy (.psyexp), E-Prime (.ebs3/.ebs2), OpenSesame "
                                   "(.osexp), jsPsych (.html/.js), Inquisit (.iqx), Presentation (.sce), Psychtoolbox "
                                   "(.m), Gorilla (task .json / spreadsheet) or PsyToolkit (.zip / .psy) experiment.")
            first: Exception | None = None
            for f in candidates:
                try:
                    path, res = import_experiment(f, dest)
                    break
                except ImportError_ as e:
                    first = first or e
            else:
                raise first  # type: ignore[misc]
        else:
            path, res = import_experiment(src, dest)
        out_dir = path.parent
        return {"path": str(path.relative_to(self.root)), "platform": res.platform, "source": Path(str(res.source)).name, "notes": res.notes, "stats": res.stats, "report": res.report_markdown(),
                "report_path": str((out_dir / "IMPORT_REPORT.md").relative_to(self.root))
                if (out_dir / "IMPORT_REPORT.md").is_file() else None}

    @staticmethod
    def edge_file_in(src: Path, main: str | None = None) -> Path | None:
        """An EDGE experiment file (.yaml/.yml/.json with the routines:/flow: of one, readable or not) among the
        files to import: the one the researcher chose first, else the shallowest."""
        def is_edge(f: Path) -> bool:
            if f.suffix.lower() not in (".yaml", ".yml", ".json") or not f.is_file() or f.stat().st_size > 5 * 1024 * 1024:
                return False
            try:
                return looks_like_edge_text(f.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError):
                return False
        if src.is_file():
            return src if is_edge(src) else None
        if not src.is_dir():
            return None
        if main:
            from ..importers.base import inside
            chosen = inside(src, main)
            if chosen is not None and is_edge(chosen):
                return chosen
            if chosen is not None and chosen.is_file():
                from ..importers import _recognize
                try:
                    if _recognize(chosen):
                        return None     # they chose another platform's experiment: that one is imported
                except Exception:
                    pass
        found = [f for f in src.rglob("*") if not any(x.startswith(".") for x in f.relative_to(src).parts)
                 and "data" not in f.relative_to(src).parts[:-1] and is_edge(f)]
        return min(found, key=lambda f: (len(f.relative_to(src).parts), str(f))) if found else None

    def adopt_edge_file(self, src: Path, file: Path, dest: Path | None) -> dict[str, Any]:
        """Importing an EDGE experiment: nothing to convert. The uploaded folder becomes the experiment's folder
        (next to the others), and the file opens; when it can't be read, the YAML mistake is reported with its
        line, and the builder offers to fix the text (``unreadable``)."""
        import shutil
        target = file
        if src.is_dir() and dest is not None and src.resolve() != self.root:
            stem = re.sub(r"[^\w-]+", "_", file.stem).strip("_") or "experiment"
            folder, n = self.root / stem, 2
            while folder.exists():
                folder, n = self.root / f"{stem}_{n}", n + 1
            rel = file.relative_to(src)
            shutil.move(str(src), str(folder))
            target = folder / rel
            try:
                if dest.is_dir() and not any(dest.iterdir()):
                    dest.rmdir()
            except OSError:
                pass
        out: dict[str, Any] = {"path": str(target.relative_to(self.root)), "platform": "EDGE", "edge": True,
                               "notes": [], "stats": {}, "report": ""}
        try:
            storage.load_document(target)
        except storage.DocumentError as e:
            out.update(unreadable=True, mistake=str(e).replace(str(target), out["path"]), line=e.line, column=e.column,
                       problem=e.problem)
        return out

    def open_bundle(self, bundle: Path) -> dict[str, Any]:
        """Unpack a .edgez bundle (made with Share as one file) into a new folder next to the others."""
        import zipfile
        try:
            with zipfile.ZipFile(bundle) as z:
                manifest = json.loads(z.read("manifest.json"))
        except (zipfile.BadZipFile, KeyError, ValueError) as e:
            raise storage.DocumentError(f"{bundle.name} is not an EDGE bundle (.edgez): it can't be opened") from e
        stem = re.sub(r"[^\w-]+", "_", Path(str(manifest.get("source") or bundle.stem)).stem).strip("_") or "experiment"
        dest, n = self.root / stem, 2
        while dest.exists():
            dest, n = self.root / f"{stem}_{n}", n + 1
        path = storage.import_bundle(bundle, dest)
        return {"path": str(path.relative_to(self.root)), "platform": "EDGE bundle", "bundle": True, "notes": [],
                "stats": {}, "report": ""}

    # --------------------------------------------------------------- data
    def sessions(self, include_dry_runs: bool) -> list[dict[str, Any]]:
        from ..export import SessionTables, find_sessions, timing_row
        out = []
        for root in find_sessions(self.root, include_dry_runs):
            try:
                row = timing_row(SessionTables(root))
                rel = root.relative_to(self.root)
                row["path"] = str(rel)
                if "dry_runs" in rel.parts:          # test runs and Try-it sessions, never a participant's
                    row["dry_run"] = True
                    row["kind"] = "try" if root.parent.name == "try" else "test"
                out.append(row)
            except Exception as e:
                out.append({"path": str(root.relative_to(self.root)), "error": str(e)})
        return sorted(out, key=lambda r: r.get("started") or "", reverse=True)

    def session_tables(self, rel: str) -> dict[str, Any]:
        from ..export import SessionTables, session_tables
        from ..report import analyze_session
        root = self.safe_path(rel)
        tables = session_tables(SessionTables(root))
        out: dict[str, Any] = {k: {"columns": c, "rows": r[:300], "total": len(r)} for k, (c, r) in tables.items()
                               if k in ("trials", "summary", "dictionary", "measures")}
        out["report"] = analyze_session(root)
        return out

    def analysis(self, rel: str, kind: str | None = None, options: dict[str, Any] | None = None) -> dict[str, Any]:
        """What a session can be analysed for (kind None), or run one analysis (edge/analysis/builder_api.py)."""
        from ..analysis import AnalysisError, analysis_info
        from ..analysis.builder_api import run
        root = self.safe_path(rel)
        try:
            return analysis_info(str(root)) if kind is None else run(root, self.root, kind, options or {})
        except AnalysisError as e:
            raise BadRequest(str(e)) from None

    def export(self, rel: str, formats: list[str], layout: str, include_dry_runs: bool) -> dict[str, Any]:
        from ..export import NoSessions, export_many, export_session
        p = self.safe_path(rel)
        if (p / "session.json").exists():
            files = export_session(p, formats, None, layout)
        else:
            try:
                files = [Path(f) for f in export_many(p, formats, None, include_dry_runs, layout=layout)["files"]]
            except NoSessions as e:     # in the builder's words: no folder paths, no command-line options
                raise BadRequest("There are no participant sessions to export yet"
                                 + (f": so far there {'is' if e.tests == 1 else 'are'} only {e.tests} test "
                                    f"run{'' if e.tests == 1 else 's'}. To export {'it' if e.tests == 1 else 'them'}, "
                                    "choose the test runs in the Export all sessions menu." if e.tests else ".")) from None
        return {"files": [str(Path(f).resolve().relative_to(self.root)) for f in files]}

    def experiment(self, data: dict[str, Any], rel: str | None):
        from ..model import Experiment
        base = self.safe_path(rel).parent if rel else self.root
        return Experiment.from_dict(data, base_dir=base)

    def validate(self, data: dict[str, Any], rel: str | None) -> list[dict[str, str]]:
        try:
            return [i.to_dict() for i in self.experiment(data, rel).validate()]
        except Exception as e:
            return [{"level": "error", "where": "experiment", "message": str(e), "hint": ""}]

    def recording(self, data: dict[str, Any], rel: str | None) -> dict[str, Any]:
        """What the experiment records and measures, for the "Measures & data" panel."""
        from ..measures import ROLES, SUMMARIES, describe, recording_plan, suggest_measures, validate_measures
        exp = self.experiment(data, rel)
        plan = recording_plan(exp)
        have = {str(m.get("column")) for m in exp.measures or [] if isinstance(m, dict)}
        return {"plan": plan, "lines": describe(exp), "roles": ROLES, "summaries": list(SUMMARIES),
                "suggestions": [m for m in suggest_measures(exp, plan) if m["column"] not in have],
                "issues": [i.to_dict() for i in validate_measures(exp)]}

    def dry_run(self, data: dict[str, Any], rel: str | None, participant: dict[str, Any]) -> dict[str, Any]:
        from ..engine import run_experiment
        from ..report import analyze_session

        exp = self.experiment(data, rel)
        errors = [i for i in exp.validate() if i.level == "error"]
        if errors:
            return {"ok": False, "issues": [i.to_dict() for i in errors]}
        logs: list[str] = []
        data_dir = self.dry_runs_dir(data, rel)
        try:
            summary = run_experiment(exp, dry_run=True, participant=participant or None,
                                     data_dir=str(data_dir), log=lambda *a: logs.append(" ".join(map(str, a))))
        except Exception as e:      # the experiment itself failed while running: an answer, not a server error
            from ..diagnostics import format_report, plain_error
            rep = getattr(e, "report", None) or {"type": type(e).__name__, "message": str(e)}
            return {"ok": False, "stopped": True, "problem": plain_error(rep, data),
                    "raw": format_report(rep) if rep.get("phase") else f"{type(e).__name__}: {e}", "log": logs[-20:]}
        rep = analyze_session(summary["data_dir"])
        trials_path = Path(summary["data_dir"]) / "trials.jsonl"
        rows = [json.loads(l) for l in trials_path.read_text().splitlines()[:200] if l.strip()]
        try:
            from ..export import SessionTables, wide_trials
            n_trials = sum(1 for r in wide_trials(SessionTables(summary["data_dir"]))[1] if r.get("loop"))
        except Exception:
            n_trials = None
        return {"ok": True, "summary": summary, "report": rep, "trials": rows, "n_trials": n_trials, "log": logs}

    def unread_code(self, data: dict[str, Any], rel: str | None, reviewed: Any = None) -> list[dict[str, str]]:
        """Code components of this document the assistant wrote that nobody has marked as read."""
        if not rel:
            return []
        try:
            from ..assistant.jobs import unread_code
            return unread_code(self.safe_path(rel).parent, data, reviewed or ())
        except Exception:
            return []

    def dry_runs_dir(self, data: dict[str, Any], rel: str | None) -> Path:
        """Where test runs and Try-it sessions go: <experiment folder>/<data dir>/dry_runs, as `edge run --dry-run`
        and MCP dry_run do, so Data › Tests & tries lists them; <root>/data/dry_runs for a never-saved experiment."""
        if rel:
            try:
                base = self.safe_path(rel).parent
                ddir = str(((data.get("settings") or {}).get("data") or {}).get("dir") or "data")
                d = (base / ddir / "dry_runs").resolve()
                if self.root in d.parents:
                    return d
            except Exception:
                pass
        return self.root / "data" / "dry_runs"

    def last_test(self, data: dict[str, Any], rel: str, saved: bool = False) -> dict[str, Any]:
        """The newest test run of exactly this document (by its fingerprint in session.json, or the experiment.yaml
        the run saved, compared without empty defaults such as ``options: {}``), so a reload, the assistant's test
        run or `edge run --dry-run` count as "tested" in the builder. Also the newest Try it of the whole experiment.
        → {"found": False, "tried": …} or {"found": True, "ok", "at", "trials", "path", "tried": {"at"} | None}"""
        import hashlib
        from ..export import SessionTables, wide_trials

        def sha(doc: Any) -> str:
            return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()

        def norm(doc: Any, try_copy: bool = False) -> str:
            def clean(v: Any) -> Any:
                if isinstance(v, dict):
                    out = {k: clean(x) for k, x in v.items()}
                    return {k: x for k, x in out.items() if x != {}}
                if isinstance(v, list):
                    return [clean(x) for x in v]
                return v
            d = clean(copy.deepcopy(doc)) if isinstance(doc, dict) else {}
            if try_copy:         # a Try it runs a copy without exports (edge/play.py)
                (d.get("settings") or {}).get("data", {}).pop("exports", None)
                d = clean(d)
            return json.dumps(d, sort_keys=True, default=str)

        docs = [data]
        if saved:            # the open document is the file on disk: a run of the file counts too
            try:
                docs.append(storage.load_document(self.safe_path(rel)).doc)
            except Exception:
                pass
        want = {sha(d) for d in docs}
        want_norm = {norm(d) for d in docs}
        want_try = {norm(mouse_is_gaze(d), True) for d in docs}       # Try it runs that copy (play/start)

        def same(sj: Path, info: dict[str, Any], try_copy: bool = False) -> bool:
            if not try_copy and info.get("experiment_sha256") in want:
                return True
            y = sj.parent / "experiment.yaml"
            try:
                if not y.is_file() or y.stat().st_size > 5_000_000:
                    return False
                run_doc = storage.load_document(y).doc
            except Exception:
                return False
            return norm(run_doc, try_copy) in (want_try if try_copy else want_norm)

        folder = self.dry_runs_dir(data, rel)
        out: dict[str, Any] = {"found": False, "tried": None}
        if not folder.is_dir():
            return out
        tries = sorted((p for p in (folder / "try").glob("*/session.json")), key=lambda p: p.stat().st_mtime, reverse=True)
        for sj in tries[:40]:
            try:
                info = json.loads(sj.read_text(encoding="utf-8"))
            except Exception:
                continue
            if same(sj, info, try_copy=True):
                out["tried"] = {"at": info.get("ended") or info.get("started"), "path": str(sj.parent.relative_to(self.root))}
                break
        runs = sorted((p for p in folder.glob("*/session.json")), key=lambda p: p.stat().st_mtime, reverse=True)
        for sj in runs[:40]:
            try:
                info = json.loads(sj.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not same(sj, info):
                continue
            try:
                n = sum(1 for r in wide_trials(SessionTables(sj.parent))[1] if r.get("loop"))
            except Exception:
                n = None
            ok = not info.get("aborted") and not info.get("errors") and not info.get("crash")
            out.update(found=True, ok=ok, at=info.get("ended") or info.get("started"), trials=n,
                       path=str(sj.parent.relative_to(self.root)))
            return out
        return out

    # --------------------------------------------------------------- guided design
    def wizard(self, answers: dict[str, Any], save_as: str | None) -> dict[str, Any]:
        from ..wizard import WizardError, build_experiment, estimate
        notes: list[str] = []      # answers filled in, adjusted or left out; files still to provide
        try:
            doc = build_experiment(answers, notes)
        except WizardError as e:
            return {"ok": False, "error": str(e)}
        out: dict[str, Any] = {"ok": True, "experiment": doc, "notes": notes}
        base = self.root
        if save_as:
            p = self.safe_path(save_as)
            if p.exists():
                return {"ok": False, "error": f"{save_as} already exists: choose another name"}
            storage.save_document(p, doc, label="wizard")
            out["path"] = str(p.relative_to(self.root))
            out["fingerprint"] = storage.fingerprint(p)
            base = p.parent
            from ..wizard import prepare_files, write_placeholders
            if (answers.get("stimulus") or {}).get("kind") == "picture":
                (p.parent / "images").mkdir(exist_ok=True)
            out["placeholders"] = write_placeholders(doc, p.parent)
            notes += prepare_files(doc, p.parent, out["placeholders"])
        out["estimate"] = estimate(doc, base)
        out["issues"] = self.validate(doc, out.get("path"))
        return out

    def estimate(self, data: dict[str, Any], rel: str | None) -> dict[str, Any]:
        from ..wizard import estimate_experiment
        try:
            return estimate_experiment(self.experiment(data, rel))
        except Exception as e:
            return {"error": str(e)}

    def next_participant(self, rel: str) -> dict[str, Any]:
        """Suggest the next unused participant id from the experiment's data folder."""
        from ..model import Experiment
        p = self.safe_path(rel)
        exp = Experiment.load(p)
        data_dir = (p.parent / exp.settings["data"].get("dir", "data")).resolve()
        used: list[str] = []
        if self.root not in data_dir.parents and data_dir != self.root:
            data_dir = p.parent / "data"            # never look outside the experiments folder
        if data_dir.exists():
            for sj in data_dir.rglob("session.json"):
                if "dry_runs" in sj.parts:
                    continue
                try:
                    info = json.loads(sj.read_text())
                    pid = (info.get("participant") or {}).get("participant")
                    if pid is not None:
                        used.append(str(pid))
                except Exception:
                    continue
        here = str(p.relative_to(self.root))
        used += [str(st.get("participant")) for st in self.runs.values()
                 if st.get("path") == here and st.get("participant") is not None and st["proc"].poll() is None]
        nums = [int(u) for u in used if u.isdigit()]
        width = max([len(u) for u in used if u.isdigit()] + [3])
        suggestion = str((max(nums) + 1) if nums else 1).zfill(width)
        return {"suggestion": suggestion, "used": sorted(set(used)), "data_dir": str(data_dir.relative_to(self.root))
                if self.root in data_dir.parents or data_dir == self.root else str(data_dir)}

    def run_real(self, rel: str, participant: dict[str, Any], simulate: bool,
                 fullscreen: bool | None = None, mirror: bool = False, queue_entry: str | None = None) -> dict[str, Any]:
        from ..launcher import edge_command
        busy = [st for st in self.runs.values() if st["proc"].poll() is None]
        if busy:
            st = busy[0]
            raise BadRequest(f"a session is already running (participant {st.get('participant')}, {st.get('path')}): "
                             "stop it on the Run page first. Two sessions at once would take each other's keyboard "
                             "and screen")
        cmd = edge_command() + ["run", str(self.safe_path(rel)), "--report"]
        for k, v in (participant or {}).items():
            cmd += ["-f", f"{k}={v}"]
        if simulate:
            cmd.append("--simulate-devices")
        if fullscreen is not None:
            cmd.append("--fullscreen" if fullscreen else "--windowed")
        import os
        import tempfile
        from ..monitor import parse
        stop_file = Path(tempfile.gettempdir()) / f"edge-stop-{os.getpid()}-{len(self.runs)}-{int(time.time() * 1000)}"
        pause_file = stop_file.with_name(stop_file.name.replace("edge-stop-", "edge-pause-"))
        env = {**os.environ, "EDGE_MONITOR": "1", "EDGE_STOP_FILE": str(stop_file), "PYTHONUNBUFFERED": "1",
               "PYTHONSAFEPATH": "1",       # a file in the experiments folder must never shadow EDGE's own modules
               "EDGE_PAUSE_FILE": str(pause_file)}
        if mirror:          # a small picture of the participant's screen every 2 s (opt-in: it costs a little)
            env["EDGE_MIRROR"] = "2"
        proc = subprocess.Popen(cmd, cwd=str(self.root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        rid = str(proc.pid)
        mon: dict[str, Any] = {"start": None, "last": None, "history": [], "devices": None, "end": None}
        from datetime import datetime
        state = {"proc": proc, "output": [], "monitor": mon, "stop_file": stop_file, "pause_file": pause_file,
                 "simulate": bool(simulate), "mirror": bool(mirror),
                 "path": str(self.safe_path(rel).relative_to(self.root)),
                 "participant": (participant or {}).get("participant"), "session": (participant or {}).get("session"),
                 "started": datetime.now().isoformat(timespec="seconds")}
        self.runs[rid] = state

        def pump() -> None:
            for line in proc.stdout:  # type: ignore[union-attr]
                ev = parse(line.rstrip())
                if ev is None:
                    state["output"].append(line.rstrip())
                elif ev.get("type") == "trial":
                    mon["last"] = ev
                    if ev.get("responses"):
                        mon["last_response"] = ev
                    mon["history"] = (mon["history"] + [{k: ev.get(k) for k in ("n", "routine", "values", "factors", "responses",
                                                                                "elapsed")}])[-300:]
                elif ev.get("type") in ("start", "devices", "end", "quality", "screen", "hardware", "health"):
                    mon[ev["type"]] = ev
                elif ev.get("type") in ("paused", "resumed"):
                    mon["paused"] = ev if ev["type"] == "paused" else None
                elif ev.get("type") == "camera":       # a camera's small preview (edge/devices/camera.py)
                    import base64
                    state.setdefault("camera_png", {})[str(ev.get("device"))] = base64.b64decode(ev.get("png") or "")
                    mon.setdefault("camera", {})[str(ev.get("device"))] = {
                        k: ev.get(k) for k in ("w", "h", "fps_measured", "frames", "dropped")}
                elif ev.get("type") == "mirror":
                    import base64
                    state["mirror_png"] = base64.b64decode(ev.get("png") or "")
                    mon["mirror"] = {k: ev.get(k) for k in ("w", "h", "elapsed")}
                if ev is not None:
                    for listener in state.get("listeners", ()):
                        try:
                            listener(ev)
                        except Exception as e:      # the study-day bookkeeping never stops a session
                            state["output"].append(f"[edge] (study day: {type(e).__name__}: {e})")
            try:
                proc.wait()
            except Exception:
                pass
            pause_file.unlink(missing_ok=True)
            for done in state.get("on_exit", ()):
                try:
                    done()
                except Exception as e:
                    state["output"].append(f"[edge] (study day: {type(e).__name__}: {e})")

        try:        # the queue entry, the day's run log and the notes (edge/studyday.py)
            from ..studyday import on_run_started
            on_run_started(self, rid, state, queue_entry)
        except Exception as e:
            state["output"].append(f"[edge] (study day: {type(e).__name__}: {e})")
        threading.Thread(target=pump, daemon=True).start()
        return {"run_id": rid}

    def list_runs(self) -> list[dict[str, Any]]:
        """Sessions started from this builder (to find a running one again after a page reload)."""
        out = []
        for rid, st in self.runs.items():
            out.append({"run_id": rid, "path": st.get("path"), "participant": st.get("participant"),
                        "session": st.get("session"), "started": st.get("started"),
                        "running": st["proc"].poll() is None, "mirror": bool(st.get("mirror"))})
        return out

    def run_status(self, rid: str) -> dict[str, Any]:
        st = self.runs.get(rid)
        if not st:
            return {"error": "unknown run"}
        running = st["proc"].poll() is None
        if not running:
            st["stop_file"].unlink(missing_ok=True)
        return {"running": running, "returncode": st["proc"].returncode, "output": st["output"][-400:],
                "monitor": st.get("monitor"), "stopping": bool(st.get("stopping")), "pausing": bool(st.get("pausing")),
                "stop_reason": st.get("stop_reason"), "queue_entry": st.get("queue_entry"), "mirror": bool(st.get("mirror")),
                "notes": len(st.get("notes") or [])}

    def run_stop(self, rid: str) -> dict[str, Any]:
        """Ask a running session to stop (like Esc: the data so far is saved). Forced after 10 s."""
        st = self.runs.get(rid)
        if not st:
            return {"error": "unknown run"}
        if st["proc"].poll() is not None:
            return {"stopped": True}
        st["stop_file"].touch()
        st["stopping"] = True

        def force() -> None:
            if st["proc"].poll() is None:
                st["proc"].terminate()
                st["output"].append("[edge] the session did not stop by itself and was ended (data written so far is kept)")
        threading.Timer(10.0, force).start()
        return {"stopping": True}


# what each POST endpoint needs in its JSON body: field -> (type, required)
POST_FIELDS: dict[str, dict[str, tuple[type | tuple[type, ...], bool]]] = {
    "/api/import": {"source": (str, True), "out": (str, False), "main": (str, False)},
    "/api/features": {"id": (str, True), "enabled": (bool, True)},
    "/api/export": {"path": (str, True), "formats": (list, False), "layout": (str, False)},
    "/api/analyze": {"path": (str, True), "kind": (str, True), "options": (dict, False)},
    "/api/recording": {"experiment": (dict, True), "path": (str, False)},
    "/api/validate": {"experiment": (dict, True), "path": (str, False)},
    "/api/dryrun": {"experiment": (dict, True), "path": (str, False), "participant": (dict, False),
                    "reviewed_code": (list, False)},
    "/api/last_test": {"experiment": (dict, True), "path": (str, True), "saved": (bool, False)},
    "/api/device_test": {"experiment": (dict, True), "path": (str, False), "id": (str, True), "seconds": ((int, float), False)},
    "/api/preflight": {"path": (str, True), "reviewed_code": (list, False), "unreviewed": (int, False)},
    "/api/lock": {"path": (str, True)},
    "/api/system_fix": {"id": (str, False)},
    "/api/run_stop": {"id": (str, False)},
    "/api/run": {"path": (str, True), "participant": (dict, False), "fullscreen": (bool, False), "mirror": (bool, False),
                 "queue_entry": (str, False)},
    "/api/wizard": {"answers": (dict, False), "save_as": (str, False)},
    "/api/estimate": {"experiment": (dict, True), "path": (str, False)},
    "/api/play/start": {"experiment": (dict, True), "path": (str, False), "routine": (str, False), "max_trials": ((int, float), False),
                        "reviewed_code": (list, False)},
    "/api/survey/render": {"spec": (dict, False), "path": (str, False)},
    "/api/survey/instrument": {"id": (str, True)},
    "/api/rename": {"experiment": (dict, True), "kind": (str, True), "old": (str, True), "new": (str, True),
                    "routine": (str, False)},
    "/api/gamma": {"path": (str, True), "levels": (list, True), "readings": ((list, dict), True), "name": (str, False),
                   "monitor": (str, False), "save": (bool, False)},
    "/api/to_yaml": {},
    "/api/from_yaml": {"yaml": (str, True)},
    "/api/source_text": {"text": (str, True)},
    # the experiment assistant (edge/assistant/api.py)
    "/api/assistant/config": {},
    "/api/assistant/consent": {"provider": (str, True)},
    "/api/assistant/test": {"provider": (str, False), "settings": (dict, False), "deep": (bool, False)},
    "/api/assistant/ask": {"experiment": (dict, True), "path": (str, False), "message": (str, True),
                           "attachments": (list, False), "focus": (dict, False), "conversation_id": (str, False),
                           "recap": (list, False), "options": (dict, False)},
    "/api/assistant/cancel": {"id": (str, True)},
    "/api/assistant/discard": {"id": (str, True)},
    "/api/assistant/applied": {"id": (str, True)},
    "/api/assistant/detach": {"exp": (str, True), "file": (str, True)},
    "/api/assistant/reviewed": {"exp": (str, True), "hashes": (list, True)},
    # plug and play (edge/builder/hardware_api.py)
    "/api/hardware/status": {"devices": (list, True)},
    "/api/hardware/identify": {"id": (str, True)},
}
QUERY_FIELDS = {"/api/experiment": ["path"], "/api/analysis_info": ["path"], "/api/restore": ["path"], "/api/upload": ["path"],
                "/api/source_text": ["path"], "/api/version_changes": ["path", "id"],
                "/api/assistant/attach": ["exp", "name"], "/api/assistant/preview": ["exp", "file"],
                "/api/assistant/job": ["id"], "/api/assistant/conversation": ["id"],
                "/api/assistant/models": ["provider"], "/api/assistant/code": ["exp"], "/api/play/video": ["device"]}
RAW_BODY = {"/api/upload", "/api/assistant/attach", "/api/play/audio", "/api/play/video"}      # the body is a file, not JSON


def _add_studyday_fields() -> None:
    from ..studyday import POST_FIELDS as SD_POST, QUERY_FIELDS as SD_QUERY
    POST_FIELDS.update(SD_POST)
    QUERY_FIELDS.update(SD_QUERY)


_add_studyday_fields()
ATTACH_LIMIT = 60 * 1024 * 1024


def check_fields(path: str, body: Any, query: dict[str, str]) -> None:
    """Raise BadRequest when a POST body or query lacks what the endpoint needs, naming the field."""
    for k in QUERY_FIELDS.get(path, []):
        if not query.get(k):
            raise BadRequest(f"the request needs ?{k}=…")
    spec = POST_FIELDS.get(path)
    if spec is None:
        return
    if not isinstance(body, dict):
        raise BadRequest("the request body must be a JSON object")
    for k, (kind, required) in spec.items():
        v = body.get(k)
        if v is None:
            if required:
                raise BadRequest(f"the request needs '{k}'")
            continue
        if kind is dict and not isinstance(v, dict) or kind is list and not isinstance(v, list) \
                or kind is str and not isinstance(v, str) or kind is bool and not isinstance(v, bool) \
                or isinstance(kind, tuple) and (isinstance(v, bool) or not isinstance(v, kind)):
            want = {dict: "an object", list: "a list", str: "text", bool: "true/false"}.get(kind, "a number")
            raise BadRequest(f"'{k}' must be {want}")


def make_handler(app: BuilderApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # quiet
            pass

        def handle(self) -> None:
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass      # the browser reloaded or closed the page mid-request: nothing to report

        def _send(self, code: int, body: bytes, ctype: str = "application/json", sandbox: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if sandbox:   # a user's file (page, svg …): shown in its own origin, so it can't call this API
                self.send_header("Content-Security-Policy", "sandbox allow-scripts allow-forms")
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass      # the page went away (reloaded or closed) before the answer arrived

        def _send_range(self, p: Path, ctype: str) -> None:
            """Part of a video or sound file (HTTP Range: bytes=a-b), so the browser can seek in it."""
            size = p.stat().st_size
            m = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
            if not m or (not m.group(1) and not m.group(2)):
                return self._send(200, p.read_bytes(), ctype)
            if m.group(1):
                a = int(m.group(1))
                b = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            else:
                a, b = max(0, size - int(m.group(2))), size - 1
            if a >= size or a > b:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            with p.open("rb") as f:
                f.seek(a)
                data = f.read(b - a + 1)
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            try:
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return None

        def _guard(self) -> bool:
            why = request_allowed(self.headers, self.command, urlparse(self.path).path, app.page_key)
            if why:
                self._json({"error": why}, 403)
                return False
            return True

        def _json(self, obj: Any, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=str).encode())

        def _body(self) -> Any:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_JSON_BODY:
                raise BadRequest("request too large")
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except ValueError as e:
                raise BadRequest(f"the request body is not valid JSON ({e})") from None

        def _body_cached(self) -> Any:
            if not hasattr(self, "_body_value"):
                self._body_value = self._body()
            return self._body_value

        def _raw(self, limit: int = 200 * 1024 * 1024) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("file too large")
            return self.rfile.read(n)

        def _feature_off(self, path: str) -> bool:
            """A turned-off feature's endpoint (edge/features.py ROUTES): 403 {error, feature}, nothing of it runs."""
            from .. import features
            fid = features.route_feature(self.command, path)
            if fid:
                self._json(features.refusal(fid), 403)
                return True
            return False

        def do_GET(self) -> None:  # noqa: N802
            if not self._guard():
                return None
            u = urlparse(self.path)
            if self._feature_off(u.path):
                return None
            q = Query({k: v[0] for k, v in parse_qs(u.query).items()})
            try:
                if u.path in ("/", "/index.html"):
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if u.path.startswith("/static/"):
                    f = (STATIC / u.path[len("/static/"):]).resolve()
                    if STATIC.resolve() not in f.parents or not f.exists():
                        return self._json({"error": "not found"}, 404)
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")
                if u.path == "/favicon.ico" or u.path.startswith("/assets/"):
                    name = "edge-32.png" if u.path == "/favicon.ico" else Path(u.path).name
                    f = (ASSETS / name).resolve()
                    if ASSETS.resolve() not in f.parents or not f.is_file() or f.suffix not in (".png", ".svg", ".ico"):
                        return self._json({"error": "not found"}, 404)
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")
                if u.path == "/api/schema":
                    return self._json(schema())
                if u.path == "/api/files":
                    from .. import __version__, __build_date__
                    unreadable: list[dict[str, Any]] = []
                    files = app.list_files(q.get("status") == "1", unreadable)
                    return self._json({"root": str(app.root), "version": __version__, "built": __build_date__, "page_base": f"{PAGE_PREFIX}{app.page_key}/",
                                       "files": files, "unreadable": unreadable})
                if u.path == "/api/runs":
                    return self._json({"runs": app.list_runs()})
                if u.path == "/api/features":     # ⋯ › Preferences › Features (edge/features.py)
                    from .. import features
                    return self._json({"features": features.all_features()})
                if u.path.startswith("/api/assistant/"):
                    from ..assistant import api as assistant_api
                    check_fields(u.path, None, q)
                    return self._json(*assistant_api.handle(app, "GET", u.path, q, None))
                if u.path.startswith("/api/studyday/"):     # (POST_FIELDS describe the POSTs of the same paths)
                    return self._studyday("GET", u.path, q, None)
                if u.path.startswith("/api/edit/"):      # editing helpers (edit_api.py): trial-list files
                    from . import edit_api
                    return self._json(*edit_api.handle(app, "GET", u.path, q, None))
                if u.path.startswith("/api/hardware/"):  # plug and play (hardware_api.py)
                    from . import hardware_api
                    return self._json(*hardware_api.handle(app, "GET", u.path, q, None))
                if u.path == "/api/library" or u.path.startswith("/api/library/"):   # the task library (library_api.py)
                    from . import library_api
                    return self._json(*library_api.handle(app, "GET", u.path, q, None))
                if u.path == "/api/experiment":
                    return self._json(app.load(q["path"]))
                if u.path == "/api/support_bundle":
                    import tempfile
                    from ..support import make_bundle
                    with tempfile.TemporaryDirectory() as td:
                        res = make_bundle(app.safe_path(q["path"]), Path(td) / "support.zip")
                        data = Path(res["bundle"]).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="support_{Path(q["path"]).stem}.zip"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return None
                if u.path == "/api/verify":
                    from ..reproduce import verify
                    return self._json(verify(app.safe_path(q["path"]), golden=q.get("golden", "1") == "1"))
                if u.path == "/api/system_check":
                    from ..syscheck import run_checks
                    exp = None
                    if q.get("path"):
                        from ..model import Experiment
                        exp = Experiment.load(app.safe_path(q["path"]))
                    return self._json({"checks": [c.to_dict() for c in run_checks(exp)]})
                if u.path == "/api/assets":
                    return self._json(app.list_assets(q.get("exp") or None, q.get("kind", "image")))
                if u.path == "/api/fingerprint":
                    return self._json({"fingerprint": storage.fingerprint(app.safe_path(q["path"]))})
                if u.path == "/api/backups":
                    p = app.safe_path(q["path"])
                    return self._json({"backups": [{k: v for k, v in b.items() if k != "path"}
                                                   for b in storage.list_backups(p)],
                                       "versions": storage.list_versions(p)})
                if u.path == "/api/version_changes":       # History: what restoring a version would change
                    return self._json(storage.version_changes(app.safe_path(q["path"]), q["id"]))
                if u.path == "/api/source_text":           # the text of a file that can't be read, to fix it
                    return self._json(app.source_text(q["path"]))
                if u.path == "/api/bundle":
                    import tempfile
                    with tempfile.TemporaryDirectory() as td:
                        res = storage.export_bundle(app.safe_path(q["path"]), Path(td) / "bundle.edgez")
                        data = Path(res["bundle"]).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="{Path(q["path"]).stem}.edgez"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return None
                if u.path == "/api/sessions":
                    return self._json({"sessions": app.sessions(q.get("dry_runs") == "1")})
                if u.path == "/api/session_tables":
                    return self._json(app.session_tables(q["path"]))
                if u.path == "/api/analysis_info":
                    check_fields(u.path, None, q)
                    return self._json(app.analysis(q["path"]))
                if u.path.startswith(PAGE_PREFIX):     # same as /api/file, by path: relative links resolve in the folder
                    key, _, rel = u.path[len(PAGE_PREFIX):].partition("/")
                    if key != app.page_key:
                        return self._json({"error": "not found"}, 404)
                    p = app.safe_path(unquote(rel))
                    if not p.is_file():
                        return self._json({"error": "file not found"}, 404)
                    ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                    return self._send(200, p.read_bytes(), ctype, sandbox=ctype in ACTIVE_CONTENT)
                if u.path == "/api/file":
                    p = app.safe_path(q["path"])
                    if not p.is_file():          # a bare picture/sound name: the runtime also looks in images/, sounds/ …
                        from ..mediapaths import media_path
                        p = media_path(p.parent, p.name)
                    if not p.is_file():
                        return self._json({"error": f"file not found: {q['path']}"}, 404)
                    if q.get("download"):
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
                        data = p.read_bytes()
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return None
                    ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                    if self.headers.get("Range") and ctype.startswith(("video/", "audio/")):
                        return self._send_range(p, ctype)        # a <video> element seeks with byte ranges
                    return self._send(200, p.read_bytes(), ctype, sandbox=ctype in ACTIVE_CONTENT)
                if u.path == "/api/conditions":
                    from ..conditions import load_conditions
                    base = app.safe_path(q.get("exp", ".")).parent if q.get("exp") else app.root
                    spec: Any = json.loads(q["spec"])
                    if isinstance(spec, str) and not spec.startswith("$") and app.root not in (base / spec).resolve().parents:
                        raise PermissionError("a conditions file must be inside the experiments folder")
                    try:
                        return self._json({"rows": load_conditions(spec, base)[:500]})
                    except FileNotFoundError:
                        name = spec if isinstance(spec, str) else (spec.get("file") if isinstance(spec, dict) else "")
                        folder = str(base.relative_to(app.root)).replace("\\", "/") if base != app.root else ""
                        return self._json({"error": f"{name} isn't in the experiment's folder"
                                           + (f" ({folder}/)" if folder and folder != "." else "")
                                           + ": choose the file again, or upload it (Change file…)"}, 400)
                if u.path.startswith("/api/help/"):
                    from .. import features, help as hp
                    what = u.path[len("/api/help/"):]
                    if what == "topics":
                        return self._json({"topics": hp.topics()})
                    if what == "topic":
                        return self._json({"id": q["id"], "markdown": hp.read_topic(q["id"])})
                    if what == "search":
                        return self._json({"results": hp.search(q.get("q", ""), int(q.get("limit", 12)))})
                    if what == "asset":
                        f = (hp.docs_dir() / q["path"]).resolve()
                        if hp.docs_dir().resolve() not in f.parents or not f.is_file():
                            return self._json({"error": "not found"}, 404)
                        return self._send(200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")
                    if what == "tutorials":
                        return self._json({"tutorials": [{k: t.get(k) for k in ("id", "title", "level", "minutes", "learn",
                                                                                 "description")} | {"steps": len(t["steps"])}
                                                          for t in features.available_tutorials(hp.tutorials())]})
                    if what == "tutorial":
                        from ..templates import TEMPLATES
                        t = hp.tutorial(q["id"])
                        off = features.tutorial_needs(t)
                        if off:
                            return self._json(features.refusal(off), 403)
                        start = t.get("start")
                        return self._json({"tutorial": t, "start_doc": TEMPLATES.get(start) if start and start != "keep" else None})
                    return self._json({"error": "not found"}, 404)
                if u.path == "/api/template":
                    from ..templates import TEMPLATES
                    return self._json(TEMPLATES[q["name"]])
                if u.path == "/api/scan":
                    from ..scan import scan_all
                    return self._json(scan_all(timeout=float(q.get("timeout", 1.5))))
                if u.path == "/api/run_status":
                    return self._json(app.run_status(q["id"]))
                if u.path == "/api/run_camera":      # a camera's latest small preview of a running session (PNG)
                    st = app.runs.get(q["id"])
                    png = ((st or {}).get("camera_png") or {}).get(q["device"])
                    if not png:
                        return self._json({"error": "no picture from that camera yet"}, 404)
                    return self._send(200, png, "image/png")
                if u.path == "/api/next_participant":
                    return self._json(app.next_participant(q["path"]))
                if u.path == "/api/play/frame":
                    return self._json(app.play.frame(int(q.get("sound", 0))))
                return self._json({"error": "not found"}, 404)
            except Exception as e:
                return self._client_error(e)

        def do_POST(self) -> None:  # noqa: N802
            if not self._guard():
                return None
            u = urlparse(self.path)
            if self._feature_off(u.path):
                return None
            q = Query({k: v[0] for k, v in parse_qs(u.query).items()})
            try:
                if u.path.startswith("/api/assistant/") and u.path not in RAW_BODY \
                        and "application/json" not in (self.headers.get("Content-Type") or "").lower():
                    # a form or text/plain "simple request" from another page never reaches the assistant
                    return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                check_fields(u.path, None if u.path in RAW_BODY else self._body_cached(), q)
                if u.path.startswith("/api/studyday/"):
                    if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                        return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                    return self._studyday("POST", u.path, q, self._body_cached())
                if u.path.startswith("/api/assistant/"):
                    from ..assistant import api as assistant_api
                    if u.path == "/api/assistant/attach":
                        if int(self.headers.get("Content-Length") or 0) > ATTACH_LIMIT:
                            return self._json({"error": "The file is too large to attach (the limit is 50 MB).",
                                               "code": "too_large"}, 400)
                        body_in: Any = self._raw(ATTACH_LIMIT)
                    else:
                        body_in = self._body_cached()
                    return self._json(*assistant_api.handle(app, "POST", u.path, q, body_in))
                if u.path.startswith("/api/edit/"):      # expression checks, paste with files, trial-list files
                    if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                        return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                    from . import edit_api
                    return self._json(*edit_api.handle(app, "POST", u.path, q, self._body_cached()))
                if u.path.startswith("/api/hardware/"):  # plug and play: the experiment's devices' status, Identify
                    if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                        return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                    from . import hardware_api
                    return self._json(*hardware_api.handle(app, "POST", u.path, q, self._body_cached()))
                if u.path.startswith("/api/library/"):   # the task library: copy a task into the builder's folder
                    if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                        return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                    from . import library_api
                    return self._json(*library_api.handle(app, "POST", u.path, q, self._body_cached()))
                if u.path == "/api/upload":
                    dest = app.safe_path(q["path"])
                    if dest.suffix.lower() in BLOCKED_UPLOAD_SUFFIXES or dest.name.startswith("."):
                        return self._json({"error": f"files of type {dest.suffix or dest.name} can't be uploaded here"}, 400)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(self._raw())
                    return self._json({"saved": str(dest.relative_to(app.root))})
                if u.path == "/api/play/audio":
                    # a microphone item's recording from Try it: saved only under a name that item asked for, into
                    # that Try it's own session folder (edge/play.py BrowserBackend.save_audio), never a path from here
                    return self._json(app.play.audio(q["file"], self._raw(AUDIO_UPLOAD_LIMIT)))
                if u.path == "/api/play/video":
                    # the browser's camera recording from Try it (opt-in): saved only for a camera device of the
                    # running Try it, as video/<device>.webm in its session folder (edge/play.py save_video)
                    return self._json(app.play.video(q["device"], self._raw(VIDEO_UPLOAD_LIMIT)))
                body = self._body_cached()
                if u.path == "/api/features":
                    from .. import features
                    if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                        return self._json({"error": "send the request as JSON (Content-Type: application/json)"}, 415)
                    try:
                        row = features.set_feature(body["id"], body["enabled"])
                    except features.FeatureError as e:
                        return self._json({"error": str(e)}, 400)
                    w = getattr(app, "hardware_watcher", None)
                    if row["id"] == "plug_and_play" and not row["enabled"] and w is not None:
                        w.stop()              # plug and play turned off: stop watching the ports now
                    return self._json({"ok": True, "feature": row, "features": features.all_features()})
                if u.path == "/api/import":
                    from .. import features
                    from ..importers import ImportError_
                    if not features.enabled("importers") and not str(body["source"]).lower().endswith(".edgez"):
                        return self._json(features.refusal("importers"), 403)     # an EDGE bundle still opens
                    try:
                        return self._json(app.import_source(body["source"], body.get("out"), body.get("main")))
                    except (ImportError_, storage.DocumentError) as e:
                        return self._json({"error": str(e)}, 400)
                if u.path == "/api/experiment":
                    try:
                        return self._json(app.save(q["path"], body, q.get("fingerprint"), q.get("force") == "1",
                                                   q.get("label"), new=q.get("new") == "1",
                                                   copy_from=q.get("copy_from") or None, auto=q.get("auto") == "1"))
                    except storage.ConflictError as e:
                        return self._json({"error": str(e), "conflict": True}, 409)
                if u.path == "/api/restore":
                    p = app.safe_path(q["path"])
                    if q.get("id"):     # → also the backup of the version it replaced (Undo puts that one back)
                        return self._json(storage.restore_version(p, q["id"]))
                    return self._json({"restored": storage.restore_backup(p, None)})
                if u.path == "/api/source_text":
                    return self._json(app.save_source_text(q["path"], body["text"]))
                if u.path == "/api/analyze":
                    return self._json(app.analysis(body["path"], body["kind"], body.get("options") or {}))
                if u.path == "/api/export":
                    return self._json(app.export(body["path"], body.get("formats") or ["csv", "xlsx"],
                                                 body.get("layout", "wide"), bool(body.get("dry_runs"))))
                if u.path == "/api/recording":
                    return self._json(app.recording(body["experiment"], body.get("path")))
                if u.path == "/api/validate":
                    return self._json({"issues": app.validate(body["experiment"], body.get("path"))})
                if u.path in ("/api/dryrun", "/api/play/start"):
                    # Python the assistant wrote runs only after a person has read it (docs/ASSISTANT.md): not in a
                    # test run, not in Try it, whichever browser or page asks
                    unread = app.unread_code(body["experiment"], body.get("path"), body.get("reviewed_code"))
                    if unread:
                        names = ", ".join(f"“{c['routine']}” › {c['id']}" for c in unread[:4])
                        return self._json({"ok": False, "unread_code": unread,
                                           "error": f"Code written by the assistant hasn't been reviewed yet ({names}). "
                                                    "Read it, then press I've read it: until then it doesn't run."})
                if u.path == "/api/dryrun":
                    return self._json(app.dry_run(body["experiment"], body.get("path"), body.get("participant") or {}))
                if u.path == "/api/last_test":
                    return self._json(app.last_test(body["experiment"], body["path"], bool(body.get("saved"))))
                if u.path == "/api/device_test":
                    from ..devtest import test_experiment_device
                    exp = app.experiment(body["experiment"], body.get("path"))
                    return self._json(test_experiment_device(exp, body["id"], float(body.get("seconds", 3)),
                                                             bool(body.get("simulate"))))
                if u.path == "/api/preflight":
                    from ..preflight import run_preflight, unread_assistant_code
                    pp = app.safe_path(body["path"])
                    unread = unread_assistant_code(pp, body.get("reviewed_code") or ())
                    if not unread and int(body.get("unreviewed") or 0) > 0:      # written in this browser, not applied yet
                        unread = ["code by the assistant"]
                    return self._json(run_preflight(pp, golden=body.get("golden", True), skip_code=unread or None))
                if u.path == "/api/gamma":       # fit photometer readings; save calibration/<name>.json
                    from ..gamma import gamma_api
                    try:
                        return self._json(gamma_api(app.safe_path(body["path"]), body))
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                if u.path == "/api/lock":
                    from ..reproduce import lock
                    return self._json(lock(app.safe_path(body["path"])))
                if u.path == "/api/system_fix":
                    from ..syscheck import apply_fix
                    try:
                        return self._json({"ok": True, "done": apply_fix(body.get("id") or q.get("id", ""))})
                    except Exception as e:
                        return self._json({"ok": False, "error": str(e)})
                if u.path == "/api/run_stop":
                    return self._json(app.run_stop(q.get("id") or body.get("id")))
                if u.path == "/api/run":
                    return self._json(app.run_real(body["path"], body.get("participant") or {}, bool(body.get("simulate")),
                                                   body.get("fullscreen"), bool(body.get("mirror")),
                                                   body.get("queue_entry") or None))
                if u.path == "/api/wizard":
                    return self._json(app.wizard(body.get("answers") or {}, body.get("save_as")))
                if u.path == "/api/estimate":
                    return self._json(app.estimate(body["experiment"], body.get("path")))
                if u.path == "/api/play/start":
                    rel = body.get("path")
                    base = app.safe_path(rel).parent if rel else app.root
                    try:
                        return self._json(app.play.start(mouse_is_gaze(body["experiment"]), base, body.get("routine"),
                                                         int(body.get("max_trials") or 5),
                                                         data_root=app.dry_runs_dir(body["experiment"], rel) / "try"))
                    except (ValueError, KeyError) as e:     # the message itself (a KeyError's str() adds quotes)
                        msg = e.args[0] if e.args and isinstance(e.args[0], str) else str(e)
                        return self._json({"ok": False, "error": msg})
                if u.path == "/api/survey/render":
                    from ..survey import render_html, validate
                    spec = body.get("spec") or {}
                    problems = validate(spec.get("questions") or [], spec.get("scores") or {})
                    if problems:
                        return self._json({"problems": problems})
                    rel = body.get("path")
                    folder = (str(Path(rel).parent).replace("\\", "/") + "/") if rel and str(Path(rel).parent) != "." else ""
                    page, flat, _ = render_html(spec, asset_prefix=f"{PAGE_PREFIX}{app.page_key}/" + quote(folder))
                    # preview: answers go nowhere, the last button just says so
                    page = page.replace("</body>", "<script>window.edge={vars:{},marker:function(){},submit:function(d){"
                                        "document.body.innerHTML='<pre style=\"padding:20px;font:13px monospace\">'+"
                                        "JSON.stringify(d,null,1).replace(/</g,'&lt;')+'</pre>';}};</script></body>")
                    return self._json({"html": page, "problems": []})
                if u.path == "/api/survey/instrument":
                    from ..survey_library import instrument
                    return self._json(instrument(body["id"]))
                if u.path == "/api/play/input":
                    return self._json(app.play.input(body))
                if u.path == "/api/play/stop":
                    return self._json(app.play.stop())
                if u.path == "/api/rename":
                    return self._json(rename_in(body["experiment"], body["kind"], body["old"], body["new"],
                                                body.get("routine")))
                if u.path == "/api/to_yaml":
                    return self._json({"yaml": storage.dumps(body)})
                if u.path == "/api/from_yaml":
                    try:
                        return self._json({"experiment": storage.loads(body["yaml"], "yaml", "YAML")})
                    except storage.DocumentError as e:
                        return self._json({"error": str(e), "line": e.line, "column": e.column,
                                           "problem": e.problem}, 400)
                return self._json({"error": "not found"}, 404)
            except Exception as e:
                return self._client_error(e)

        def _studyday(self, method: str, path: str, q: Any, body: Any) -> None:
            """The study day (participant queue, notes, pause/stop with a reason): edge/studyday.py."""
            from ..studyday import Raw, handle
            res = handle(app, method, path, q, body)
            if isinstance(res, Raw):
                if not res.filename:
                    return self._send(200, res.data, res.ctype)
                self.send_response(200)
                self.send_header("Content-Type", res.ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{res.filename}"')
                self.send_header("Content-Length", str(len(res.data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(res.data)
                return None
            if isinstance(res, tuple):
                return self._json(*res)
            return self._json(res)

        def _client_error(self, e: Exception) -> None:
            """A mistake in the request is a 400 that says what is wrong; anything else is a 500 with the trace."""
            if isinstance(e, BadRequest):
                return self._json({"error": str(e)}, 400)
            if isinstance(e, (storage.DocumentError, PermissionError, FileNotFoundError, NotADirectoryError,
                              IsADirectoryError)):
                return self._json({"error": str(e)}, 400)
            if isinstance(e, OSError) and e.errno in (36, 63, 22):     # name too long, invalid argument
                return self._json({"error": "that file name can't be used"}, 400)
            if isinstance(e, KeyError):      # a lookup that found nothing (missing fields are BadRequests)
                msg = e.args[0] if e.args and isinstance(e.args[0], str) else str(e)
                return self._json({"error": msg if " " in msg else f"not found: {msg}"}, 404)
            if isinstance(e, (TypeError, AttributeError, ValueError)):
                return self._json({"error": f"the request was not understood: {type(e).__name__}: {e}"}, 400)
            return self._json({"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}, 500)

    return Handler


def _is_builder(host: str, port: int, root: Path) -> bool:
    from urllib.request import urlopen
    try:
        with urlopen(f"http://{host}:{port}/api/files", timeout=1) as r:
            return Path(json.loads(r.read()).get("root", "")).resolve() == root.resolve()
    except Exception:
        return False


def open_in_browser(url: str, notify: Any = None) -> bool:
    """Open the builder in the default browser; if that is impossible say where to go instead."""
    try:
        ok = bool(webbrowser.open(url))
    except Exception:
        ok = False
    if not ok:
        msg = f"EDGE is running, but no web browser could be opened.\nOpen this address in your browser:\n{url}"
        print(msg)
        if notify:
            notify("EDGE is running", msg)
    return ok


def serve(root: Path, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True,
          path_query: str = "", notify: Any = None) -> None:
    app = BuilderApp(root)
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer((host, p), make_handler(app))
            port = p
            break
        except OSError:
            if _is_builder(host, p, app.root):      # already open on this folder: just show it
                url = f"http://{host}:{p}/{path_query}"
                print(f"EDGE builder is already running at {url}")
                if open_browser:
                    open_in_browser(url, notify)
                return
    if httpd is None:
        raise OSError(f"no free port between {port} and {port + 19}")
    url = f"http://{host}:{port}/{path_query}"
    print(f"EDGE builder running at {url}  (directory: {app.root})  Ctrl+C to stop")
    if open_browser:
        threading.Timer(0.5, lambda: open_in_browser(url, notify)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
