"""Saving and loading experiment documents safely.

* **Atomic writes**: the file is written to a temporary sibling and renamed into
  place, so a crash or power cut can never leave a half-written experiment.
* **Automatic backups**: every save keeps the previous version under
  ``.edge/backups/<file>/`` (rotated). ``restore_backup`` / ``edge backups``
  bring any version back. The MCP server uses this as its undo history.
* **Conflict detection**: a file's fingerprint (mtime + content hash) is
  returned on load; saving with a stale fingerprint raises
  :class:`ConflictError` instead of silently overwriting someone else's edit
  (the builder, the MCP server and your text editor can all work on one file).
* **Format migrations**: documents carry ``edge_format``; older documents are
  upgraded on load and the applied migrations are reported.
* **Friendly errors**: YAML/JSON syntax errors come back with line and column; a key given twice in
  one mapping is an error too (YAML would otherwise keep only the last one, silently).
* **Comments survive saves**: ``# comments`` in a YAML file are carried over when EDGE rewrites it
  (the layout is EDGE's own: ``{a: 1}`` on one line becomes one key per line).
* **Permissions**: a rewritten file keeps its permissions; a new file follows the umask.
* **Bundles**: ``export_bundle`` packs an experiment and every file it
  references (conditions, images, sounds) into one ``.edgez`` archive.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import yaml

FORMAT_VERSION = 2
BACKUP_DIR = ".edge/backups"
MAX_BACKUPS = 50


class DocumentError(ValueError):
    """The file can't be parsed or isn't an experiment. A syntax error carries ``line`` and ``column`` (1-based)."""

    def __init__(self, message: str = "", line: int | None = None, column: int | None = None,
                 problem: str | None = None):
        super().__init__(message)
        self.line, self.column, self.problem = line, column, problem


class ConflictError(RuntimeError):
    """The file changed on disk since it was loaded."""

    def __init__(self, path: Path, expected: str, actual: str):
        super().__init__(f"{path} was modified by someone else since it was loaded "
                         f"(expected {expected[:12]}, found {actual[:12]}); reload or save with force")
        self.path, self.expected, self.actual = path, expected, actual


# ---------------------------------------------------------------------- fingerprints
def fingerprint(path: str | Path) -> str:
    """Content hash of the file ('' if it doesn't exist)."""
    p = Path(path)
    if not p.exists():
        return ""
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------------- serialization
class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        # a routine or trial list used twice is written out twice: no &id001 / *id001 in a researcher's file
        return True


def _str_presenter(dumper, data: str):
    # multi-line strings (instructions, code) as readable block scalars
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_presenter)


class _Loader(yaml.SafeLoader):
    """SafeLoader that refuses a key given twice in one mapping (YAML keeps only the last one, silently)."""

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        if isinstance(node, yaml.MappingNode):
            seen: dict[Any, int] = {}
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=True)
                try:
                    first = seen.setdefault(key, key_node.start_mark.line)
                except TypeError:          # an unhashable key: the normal error explains it
                    continue
                if first != key_node.start_mark.line:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"'{key}' is given twice (lines {first + 1} and {key_node.start_mark.line + 1}); "
                        "only one can count: keep one, or merge them into one entry", key_node.start_mark)
        return super().construct_mapping(node, deep=deep)


def _safe_load(text: str) -> Any:
    """``yaml.safe_load`` that also refuses a key given twice."""
    loader = _Loader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


MAX_VALUES = 2_000_000      # an experiment, its aliases written out; far more is a file made to exhaust memory


def unshare(data: Any, limit: int = MAX_VALUES) -> Any:
    """A copy in which no two places share one dict or list (YAML anchors and aliases, or a template that
    reuses a definition), so editing one routine can never change another.

    A ``DocumentError`` (without the file name) for an alias inside the part it names (it would never end)
    and for aliases nested so that writing them out gives more than ``limit`` values."""
    budget = [limit]
    open_: set[int] = set()

    def copy(v: Any) -> Any:
        budget[0] -= 1
        if budget[0] < 0:
            raise DocumentError(f"its aliases (*name) repeat parts so often that it would hold more than {limit:,} "
                                "values: write the repeated parts out instead")
        if not isinstance(v, (dict, list)):
            return v
        if id(v) in open_:
            raise DocumentError("an alias (*name) points back into the part that contains it, so that part would "
                                "never end: remove that alias")
        open_.add(id(v))
        try:
            return {k: copy(x) for k, x in v.items()} if isinstance(v, dict) else [copy(x) for x in v]
        finally:
            open_.discard(id(v))
    return copy(data)


def dumps(doc: dict[str, Any], fmt: str = "yaml") -> str:
    if fmt == "json":
        return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    return yaml.dump(doc, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=110)


def _unclosed(lines: list[str]) -> tuple[str, int] | None:
    """The last “[” or “{” that is never closed (outside quotes and comments): (bracket, 1-based line)."""
    stack: list[tuple[str, int]] = []
    for n, ln in enumerate(lines, 1):
        quote = ""
        for i, c in enumerate(ln):
            if quote:
                if c == quote:
                    quote = ""
            elif c in "'\"" and (i == 0 or ln[i - 1] in " [{,:"):
                quote = c
            elif c == "#" and (i == 0 or ln[i - 1] == " "):
                break
            elif c in "[{":
                stack.append((c, n))
            elif c in "]}" and stack:
                stack.pop()
    return stack[-1] if stack else None


def yaml_problem(e: Exception, text: str) -> tuple[int | None, int | None, str]:
    """(line, column, what is wrong in plain words) for a YAML syntax error; line and column are 1-based.

    A problem found at the end of the text (a list or quote never closed) is put on the last line that has
    text, never on a line past the end of the file, and names the line where the unclosed part starts."""
    mark = getattr(e, "problem_mark", None)
    ctx = getattr(e, "context_mark", None)
    problem = str(getattr(e, "problem", None) or e)
    context = str(getattr(e, "context", None) or "")
    if mark is None:
        return None, None, problem
    lines = text.splitlines()
    line, column = mark.line, mark.column
    at_end = "<stream end>" in problem or "end of stream" in problem or line >= len(lines)
    if at_end:          # the reader only noticed at the end of the file: point at the last line with text
        line = len(lines) - 1
        while line > 0 and not lines[line].strip():
            line -= 1
        line = max(line, 0)
        column = len(lines[line]) if lines else 0
    start = f" on line {ctx.line + 1}" if ctx is not None else ""
    if "flow sequence" in context:
        plain = (f"the list that starts with “[”{start} is never closed with “]”" if at_end
                 else f"the list that starts with “[”{start} needs a comma between its items, or a closing “]”")
    elif "flow mapping" in context:
        plain = (f"the part that starts with “{{”{start} is never closed with “}}”" if at_end
                 else f"the part that starts with “{{”{start} needs a comma between its entries, or a closing “}}”")
    elif at_end and _unclosed(lines):
        ch, ln = _unclosed(lines)  # type: ignore[misc]
        plain = f"the “{ch}” on line {ln} is never closed with “{']' if ch == '[' else '}'}”"
    elif "quoted scalar" in context:
        plain = f"a quote (\" or ') opened{start} is never closed"
    elif "mapping values are not allowed" in problem:
        plain = ("there is a colon (:) where none can go. If the text itself contains “: ”, put it in quotes; "
                 "otherwise check that this line and the one above are indented correctly")
    elif "could not find expected ':'" in problem:
        plain = "a line is missing the colon between its name and its value (name: value)"
    elif "'\\t'" in problem:
        plain = "a tab is used to indent; YAML only allows spaces"
    elif "<block end>" in problem or "block collection" in context or "block mapping" in context:
        plain = ("the indentation doesn't line up with the lines above (items at one level need the same "
                 "number of spaces)")
    elif "cannot start any token" in problem:
        ch = re.search(r"character '(.+?)'", problem)
        plain = f"“{ch.group(1) if ch else '?'}” can't start a value: put the value in quotes"
    elif "undefined alias" in problem:
        plain = problem.replace("found undefined alias", "there is no anchor called") + \
            " (a *name needs a matching &name earlier)"
    else:
        plain = problem
    return line + 1, column + 1, plain


def loads(text: str, fmt: str = "yaml", source: str = "<string>") -> dict[str, Any]:
    try:
        data = json.loads(text) if fmt == "json" else unshare(_safe_load(text))
    except DocumentError as e:            # aliases that never end or write out to millions of values
        raise DocumentError(f"{source}: {e}") from None
    except RecursionError:
        raise DocumentError(f"{source}: it is nested too deeply to read (lists or mappings inside each other "
                            "hundreds of times)") from None
    except json.JSONDecodeError as e:
        raise DocumentError(f"{source}: invalid JSON at line {e.lineno}, column {e.colno}: {e.msg}",
                            e.lineno, e.colno, e.msg) from None
    except yaml.YAMLError as e:
        line, column, problem = yaml_problem(e, text)
        where = f" at line {line}, column {column}" if line else ""
        raise DocumentError(f"{source}: invalid YAML{where}: {problem}", line, column, problem) from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise DocumentError(f"{source}: an experiment must be a mapping (key: value pairs) at the top level")
    return data


def fmt_of(path: Path) -> str:
    return "json" if path.suffix.lower() == ".json" else "yaml"


# ---------------------------------------------------------------------- migrations
def _m1_code_hooks(doc: dict[str, Any]) -> bool:
    """v1 -> v2: code components used begin_routine/each_frame/end_routine."""
    changed = False
    for r in (doc.get("routines") or {}).values():
        for c in (r or {}).get("components", []) or []:
            if c.get("type") == "code":
                for old, new in (("begin_routine", "on_begin"), ("each_frame", "on_frame")):
                    if old in c:
                        c[new] = c.pop(old)
                        changed = True
                if isinstance(c.get("end_routine"), str):  # was code, not the scheduling flag
                    c["on_end"] = c.pop("end_routine")
                    changed = True
    return changed


MIGRATIONS = {1: _m1_code_hooks}  # from version -> function upgrading to version + 1


def migrate(doc: dict[str, Any]) -> list[str]:
    """Upgrade ``doc`` in place to FORMAT_VERSION. Returns descriptions of applied migrations."""
    applied = []
    v = int(doc.get("edge_format", 1) or 1)
    if v > FORMAT_VERSION:
        raise DocumentError(f"this experiment was saved by a newer EDGE (format {v}); please upgrade EDGE")
    while v < FORMAT_VERSION:
        fn = MIGRATIONS.get(v)
        if fn and fn(doc):
            applied.append(f"v{v}->v{v + 1}: {fn.__doc__.strip().splitlines()[0]}")
        v += 1
    doc["edge_format"] = FORMAT_VERSION
    return applied


# ---------------------------------------------------------------------- load / save
@dataclass
class Loaded:
    doc: dict[str, Any]
    path: Path
    fingerprint: str
    migrations: list[str] = field(default_factory=list)


def load_document(path: str | Path) -> Loaded:
    p = Path(path)
    if not p.exists():
        raise DocumentError(f"{p}: file not found")
    if p.is_dir():
        found = sorted(x.name for x in p.iterdir() if x.suffix.lower() in (".yaml", ".yml", ".json"))
        raise DocumentError(f"{p} is a folder; give the experiment file inside it"
                            + (f", e.g. {p / found[0]}" if found else " (this folder has no .yaml or .json file)"))
    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise DocumentError(f"{p}: not a text file; an experiment is a .yaml or .json file") from None
    doc = loads(text, fmt_of(p), str(p))
    if doc is not None and not isinstance(doc, dict):
        raise DocumentError(f"{p}: doesn't look like an EDGE experiment (it should start with name:, routines: and flow:)")
    if doc and not ({"routines", "flow", "name"} & set(doc)):
        if "steps" in doc and "title" in doc:
            raise DocumentError(f"{p} is a tutorial, not an experiment; start it with:  edge tutorial {doc.get('id') or p.stem}")
        raise DocumentError(f"{p}: doesn't look like an EDGE experiment (no 'routines' or 'flow')")
    applied = migrate(doc)
    return Loaded(doc, p, hashlib.sha256(raw).hexdigest(), applied)


def atomic_write(path: str | Path, data: str | bytes) -> None:
    """Write via a temporary sibling + rename. The file keeps its permissions; a new one follows the umask
    (like any other file the user creates), so colleagues and lab accounts keep their access."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode: int | None = stat.S_IMODE(os.stat(p).st_mode)
    except OSError:
        mode = None
    while True:
        tmp = str(p.parent / f".{p.name}.{secrets.token_hex(4)}.tmp")
        try:     # 0o666 minus the umask, created exclusively (never through an existing file or link)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
            break
        except FileExistsError:
            continue
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def backup_dir_for(path: Path) -> Path:
    return path.parent / BACKUP_DIR / path.name


def save_document(path: str | Path, doc: dict[str, Any], expected_fingerprint: str | None = None,
                  backup: bool = True, label: str = "", auto: bool = False) -> str:
    """Save atomically, keeping a backup of the previous version. Returns the new fingerprint.

    ``expected_fingerprint``: the fingerprint from when the caller loaded the file; if the
    file has changed since, :class:`ConflictError` is raised. Pass ``None`` to skip the check.

    Every save records what changed (``describe_changes``) for History (:func:`list_versions`).
    ``auto``: an automatic save (the builder saves a moment after each edit). A run of automatic saves keeps
    one version in History per ``AUTOSAVE_WINDOW`` seconds instead of one per edit, so History isn't flooded
    and the versions kept are worth going back to; a save by hand always keeps the previous version.
    """
    p = Path(path)
    current = fingerprint(p)
    if expected_fingerprint is not None and current and expected_fingerprint != current:
        raise ConflictError(p, expected_fingerprint, current)
    doc = dict(doc)
    doc["edge_format"] = FORMAT_VERSION
    doc = {"edge_format": doc.pop("edge_format"), **doc}  # keep it at the top of the file
    text = dumps(doc, fmt_of(p))
    if fmt_of(p) == "yaml" and p.is_file():
        try:
            old = p.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            old = ""
        if re.search(r"(?m)(^|\s)#", old):         # a comment (not just a colour such as '#111111')
            text = carry_comments(old, text)
    if backup and p.exists():
        if p.read_text(encoding="utf-8-sig") == text:
            return current  # no change: no new backup
        if not (auto and _autosave_run(p, current)):
            _make_backup(p, label)
    new_fp = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:        # what changed since the version before it in History (the newest backup)
        summary = describe_changes(_newest_backup_doc(p), doc) if backup else None
    except Exception:
        summary = None
    atomic_write(p, text)
    _record_version(p, new_fp, label, summary, auto)
    return new_fp


def _make_backup(p: Path, label: str = "") -> Path:
    bdir = backup_dir_for(p)
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    slug = ("_" + re.sub(r"[^A-Za-z0-9_-]+", "-", label)[:40]) if label else ""
    dest = bdir / f"{stamp}{slug}{p.suffix}"
    shutil.copy2(p, dest)
    backups = sorted(bdir.glob(f"*{p.suffix}"))
    for old in backups[:-MAX_BACKUPS]:
        old.unlink()
    return dest


# ---------------------------------------------------------------------- comments
class _Layout:
    """Where things are in a YAML text: the outermost key or list item starting on each line (as a path that
    survives edits: list items with an id are named by it), the lines inside multi-line text, and where the
    last value on each line ends (anything after it is a comment)."""

    def __init__(self, text: str):
        self.path_at: dict[int, tuple] = {}
        self.line_of: dict[tuple, int] = {}
        self.inside: set[int] = set()
        self.multi_start: set[int] = set()
        self.ends: dict[int, int] = {}
        self._seen: set[int] = set()
        root = yaml.compose(text, Loader=_Loader)
        if root is not None:
            self._visit(root, (), set())

    def _at(self, path: tuple, line: int) -> None:
        self.path_at.setdefault(line, path)
        self.line_of.setdefault(path, line)

    def _end(self, n: Any) -> None:
        self.ends[n.end_mark.line] = max(self.ends.get(n.end_mark.line, 0), n.end_mark.column)

    def _visit(self, n: Any, path: tuple, stack: set[int]) -> None:
        if id(n) in self._seen:      # an alias: its anchor's lines are mapped already (each node once, so
            return                   # aliases of aliases can't make this take forever)
        self._seen.add(id(n))
        if isinstance(n, yaml.ScalarNode):
            s, e = n.start_mark, n.end_mark
            if e.line > s.line:
                self.multi_start.add(s.line)
                self.inside.update(range(s.line + 1, e.line + (1 if e.column else 0)))
            self._end(n)
        elif isinstance(n, yaml.MappingNode):
            if n.flow_style:
                self._end(n)
            for k, v in n.value:
                p = path + (("key", k.value if isinstance(k, yaml.ScalarNode) else repr(k.start_mark)),)
                self._at(p, k.start_mark.line)
                self._visit(k, p, stack)
                self._visit(v, p, stack)
        elif isinstance(n, yaml.SequenceNode):
            if n.flow_style:
                self._end(n)
            seen: dict[Any, int] = {}
            for i, v in enumerate(n.value):
                name: Any = ("item", i)
                if isinstance(v, yaml.MappingNode):
                    for k, kv in v.value:
                        if isinstance(k, yaml.ScalarNode) and k.value in ("id", "loop", "statemachine", "routine") \
                                and isinstance(kv, yaml.ScalarNode):
                            name = (k.value, kv.value)
                            break
                elif isinstance(v, yaml.ScalarNode):
                    name = ("value", v.value)
                seen[name] = seen.get(name, -1) + 1
                p = path + (name + (seen[name],),)
                self._at(p, v.start_mark.line)
                self._visit(v, p, stack)


def carry_comments(old_text: str, new_text: str) -> str:
    """``new_text`` (a fresh dump of an edited document) with the ``# comments`` of ``old_text`` put back:
    a comment above a key or list item goes above the same key or item, a comment at the end of a line goes
    after the same key or item, and the comments at the top and bottom of the file stay there. Comments
    about something that was deleted are dropped. If anything could change the document's meaning, the
    comments are left out rather than risk it."""
    try:
        old, new = _Layout(old_text), _Layout(new_text)
    except yaml.YAMLError:
        return new_text
    lines = old_text.splitlines()
    out = new_text.splitlines()
    above: dict[Any, list[str]] = {}     # new line index, "top" or "end" -> comment lines to put above it
    trailing: dict[int, str] = {}
    first_content = next((i for i, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#")), len(lines))
    i = 0
    while i < len(lines):
        ln = lines[i]
        if i in old.inside or not ln.lstrip().startswith("#"):
            if i not in old.inside and i in old.ends:
                m = re.search(r"\s(#.*)$", ln[old.ends[i]:])
                if m and i in old.path_at:
                    path = old.path_at[i]
                    j = new.line_of.get(path)
                    if j is not None:
                        if j in new.multi_start or j in trailing:
                            above.setdefault(j, []).append(m.group(1))
                        else:
                            trailing[j] = m.group(1)
            i += 1
            continue
        start = i                      # a block of comment lines (blank lines between them belong to it)
        while i < len(lines) and i not in old.inside and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
            i += 1
        block = [x.strip() for x in lines[start:i]]
        while block and not block[-1]:
            block.pop()
        gap = start > 0 and not lines[start - 1].strip()
        if start < first_content:
            where: Any = "top"
        elif i >= len(lines):
            where = "end"
        else:
            path = old.path_at.get(i)
            where = new.line_of.get(path) if path is not None else None
        if where is None:
            continue
        above.setdefault(where, []).extend(([""] if gap and where != "top" else []) + block)
    if not above and not trailing:
        return new_text
    if above.get("top") and first_content > 0 and not lines[first_content - 1].strip():
        above["top"].append("")
    result: list[str] = list(above.get("top", []))
    for j, ln in enumerate(out):
        indent = ln[:len(ln) - len(ln.lstrip(" "))]
        result += [indent + c if c else "" for c in above.get(j, [])]
        result.append(f"{ln}  {trailing[j]}" if j in trailing else ln)
    result += above.get("end", [])
    text = "\n".join(result) + "\n"
    try:     # never at the price of the content
        if _safe_load(text) != _safe_load(new_text):
            return new_text
    except yaml.YAMLError:
        return new_text
    return text


# ---------------------------------------------------------------------- History: what each version changed
VERSIONS_INDEX = "versions.jsonl"     # next to the backups: one line per saved version (by content hash)
AUTOSAVE_WINDOW = 120.0               # seconds: automatic saves within this keep one version in History


def _index_path(p: Path) -> Path:
    return backup_dir_for(p) / VERSIONS_INDEX


def _version_records(p: Path) -> list[dict[str, Any]]:
    f = _index_path(p)
    out = []
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("sha"), str):
            out.append(r)
    return out


def _record_version(p: Path, sha: str, label: str = "", summary: list[str] | None = None, auto: bool = False,
                    **extra: Any) -> None:
    """Remember who made the version with this content and what it changed (History shows it)."""
    import time
    rec: dict[str, Any] = {"sha": sha, "time": time.time(), "label": label or "", "auto": bool(auto), **extra}
    if summary is not None:
        rec["summary"] = list(summary)
    f = _index_path(p)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if f.stat().st_size > 400_000:       # keep the records of the versions that still exist
            keep = {sha} | {_sha_of(Path(b["path"])) for b in list_backups(p)}
            recs = [r for r in _version_records(p) if r["sha"] in keep]
            atomic_write(f, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
    except OSError:
        pass         # History then works out the summary from the files themselves


def _sha_of(f: Path) -> str:
    try:
        return hashlib.sha256(f.read_bytes()).hexdigest()
    except OSError:
        return ""


def _record_for(records: list[dict[str, Any]], sha: str, mtime: float) -> dict[str, Any] | None:
    """The record of the version with this content written at ``mtime`` (the same content can come back,
    e.g. by restoring it: each time it was written has its own record)."""
    same = [r for r in records if r["sha"] == sha]
    return min(reversed(same), key=lambda r: abs(float(r.get("time") or 0) - mtime)) if same else None


def _autosave_run(p: Path, current_fp: str) -> bool:
    """True when the file on disk is itself an automatic save and the newest backup (the version before this
    run of automatic saves) is younger than AUTOSAVE_WINDOW: the next automatic save then replaces it."""
    backups = list_backups(p)
    if not backups:
        return False
    rec = _record_for(_version_records(p), current_fp, p.stat().st_mtime)
    if not rec or not rec.get("auto"):
        return False
    try:
        made = datetime.strptime(backups[0]["id"].split("_")[0].rsplit(".", 1)[0], "%Y%m%d-%H%M%S-%f")
    except ValueError:
        return False
    return 0 <= (datetime.now() - made).total_seconds() < AUTOSAVE_WINDOW


def _read_doc(f: Path, fmt: str) -> dict[str, Any] | None:
    try:
        return loads(f.read_bytes().decode("utf-8-sig"), fmt, str(f))
    except (OSError, UnicodeDecodeError, DocumentError):
        return None


def _newest_backup_doc(p: Path) -> dict[str, Any] | None:
    backups = list_backups(p)
    return _read_doc(Path(backups[0]["path"]), fmt_of(p)) if backups else None


def _q(name: Any) -> str:
    return f"“{name}”"


def describe_changes(old: dict[str, Any] | None, new: dict[str, Any] | None, limit: int = 12) -> list[str]:
    """What changed from ``old`` to ``new``, in plain words: ["Added screen “feedback”", "Changed “stim” on
    screen “trial”", "Changed the trial list “trials”", ...]. ``old`` None: ["Created"]. At most ``limit``
    lines (the last one says how many more)."""
    if not isinstance(new, dict):
        return []
    if not isinstance(old, dict):
        return ["Created"]
    out: list[str] = []
    same = lambda a, b: json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)  # noqa: E731
    if old.get("name") != new.get("name") and new.get("name"):
        out.append(f"Renamed the experiment to {_q(new.get('name'))}")
    ra = old.get("routines") if isinstance(old.get("routines"), dict) else {}
    rb = new.get("routines") if isinstance(new.get("routines"), dict) else {}
    added = [k for k in rb if k not in ra]
    gone = [k for k in ra if k not in rb]
    touched = set(added) | set(gone)      # screens added, removed or renamed: their place in the order is no news
    if len(added) == 1 and len(gone) == 1 and same(ra[gone[0]], rb[added[0]]):
        out.append(f"Renamed screen {_q(gone[0])} to {_q(added[0])}")
        added, gone = [], []
    out += [f"Added screen {_q(k)}" for k in added] + [f"Removed screen {_q(k)}" for k in gone]
    for rid in rb:
        if rid not in ra or same(ra[rid], rb[rid]):
            continue
        a = ra[rid] if isinstance(ra[rid], dict) else {}
        b = rb[rid] if isinstance(rb[rid], dict) else {}
        ca = [c for c in a.get("components") or [] if isinstance(c, dict)]
        cb = [c for c in b.get("components") or [] if isinstance(c, dict)]
        ida, idb = {c.get("id"): c for c in ca}, {c.get("id"): c for c in cb}
        plus = [i for i in idb if i not in ida]
        minus = [i for i in ida if i not in idb]
        out += [f"Added {_q(i)} to screen {_q(rid)}" for i in plus]
        out += [f"Removed {_q(i)} from screen {_q(rid)}" for i in minus]
        out += [f"Changed {_q(i)} on screen {_q(rid)}" for i in idb if i in ida and not same(ida[i], idb[i])]
        if [i for i in ida if i in idb] != [i for i in idb if i in ida]:
            out.append(f"Reordered the items on screen {_q(rid)}")
        if not same({k: v for k, v in a.items() if k != "components"}, {k: v for k, v in b.items() if k != "components"}):
            out.append(f"Changed the timing or settings of screen {_q(rid)}")

    def loops(flow: Any, acc: dict[str, Any]) -> dict[str, Any]:
        for n in flow if isinstance(flow, list) else []:
            if isinstance(n, dict):
                if "loop" in n:
                    acc.setdefault(str(n.get("loop")), n)
                for k in ("children", "then", "else", "body"):
                    loops(n.get(k), acc)
                for st in (n.get("states") or {}).values() if isinstance(n.get("states"), dict) else []:
                    if isinstance(st, dict):
                        loops(st.get("children") or st.get("flow"), acc)
        return acc
    la, lb = loops(old.get("flow"), {}), loops(new.get("flow"), {})
    out += [f"Added the trial list {_q(k)}" for k in lb if k not in la]
    out += [f"Removed the trial list {_q(k)}" for k in la if k not in lb]
    changed_lists = [k for k in lb if k in la and not same({x: y for x, y in la[k].items() if x != "children"},
                                                            {x: y for x, y in lb[k].items() if x != "children"})]
    out += [f"Changed the trial list {_q(k)}" for k in changed_lists]

    def order(flow: Any) -> Any:      # the flow without the trial lists' rows and settings: what runs when
        if isinstance(flow, list):
            return [order(n) for n in flow if not (isinstance(n, str) and n in touched)
                    and not (isinstance(n, dict) and n.get("routine") in touched)]
        if isinstance(flow, dict):
            return {k: order(v) for k, v in flow.items() if k in ("loop", "routine", "children", "then", "else",
                                                                 "if", "body", "states", "flow", "branch")}
        return flow
    if not same(order(old.get("flow")), order(new.get("flow"))):
        out.append("Changed the order of the experiment")
    da = [d for d in old.get("devices") or [] if isinstance(d, dict)]
    db = [d for d in new.get("devices") or [] if isinstance(d, dict)]
    dname = lambda d: d.get("name") or d.get("id") or d.get("type") or "device"  # noqa: E731
    na, nb = [dname(d) for d in da], [dname(d) for d in db]
    out += [f"Added the device {_q(n)}" for n in nb if n not in na]
    out += [f"Removed the device {_q(n)}" for n in na if n not in nb]
    out += [f"Changed the device {_q(dname(d))}" for d in db
            if dname(d) in na and not same(d, da[na.index(dname(d))])]
    words = {"settings": "the experiment settings", "variables": "the variables", "measures": "the measures",
             "description": "the description", "workflow": "the workflow", "participant": "the participant form"}
    for k in sorted(set(old) | set(new)):
        if k in ("name", "routines", "flow", "devices", "edge_format") or same(old.get(k), new.get(k)) \
                or (not old.get(k) and not new.get(k)):        # missing and empty ({} or []) are the same
            continue
        out.append(f"Changed {words.get(k, _q(k))}")
    if len(out) > limit:
        out = out[:limit - 1] + [f"… and {len(out) - limit + 1} more changes"]
    return out


def list_versions(path: str | Path) -> list[dict[str, Any]]:
    """History, newest first: the current version, then each backup. Every entry says when that version was
    written (with seconds), who made it (``label``: "builder", "autosave", "wizard", a change made by Claude …)
    and what it changed from the version before it (``summary``). Entries: {"id" (None for the current
    version), "current", "time", "label", "summary", "auto", "kept_on_restore"}."""
    p = Path(path)
    fmt = fmt_of(p)
    backups = list_backups(p)
    files: list[tuple[str | None, Path, str]] = ([(None, p, "")] if p.is_file() else []) +         [(b["id"], Path(b["path"]), b["label"]) for b in backups]
    records = _version_records(p)
    out = []
    for i, (vid, f, blabel) in enumerate(files):
        sha = _sha_of(f)
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        rec = _record_for(records, sha, mtime)
        older = files[i + 1] if i + 1 < len(files) else None
        if rec is not None:
            label = rec.get("label") or ""
        elif older is not None:     # the backup made by the save that wrote this version carries its label
            label = "restored" if "before restore" in older[2] else older[2]
        else:
            label = ""
        summary = rec.get("summary") if rec is not None and isinstance(rec.get("summary"), list) else None
        if summary is None:
            summary = describe_changes(_read_doc(older[1], fmt), _read_doc(f, fmt)) if older is not None else []
        out.append({"id": vid, "current": vid is None, "time": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                    "label": label, "summary": summary, "auto": bool(rec and rec.get("auto")),
                    "restored_from": (rec or {}).get("restored_from"),
                    "kept_on_restore": "before restore" in blabel})
    return out


def version_changes(path: str | Path, backup_id: str) -> dict[str, Any]:
    """What changed between a saved version and the current one (before restoring it): the plain-words list
    (``changes``, from the version to now) and the line-by-line difference of the two files (``diff``)."""
    import difflib
    p = Path(path)
    chosen = next((b for b in list_backups(p) if b["id"] == backup_id), None)
    if chosen is None:
        raise DocumentError(f"version '{backup_id}' not found")
    f = Path(chosen["path"])
    old_text = f.read_bytes().decode("utf-8-sig", "replace")
    new_text = p.read_bytes().decode("utf-8-sig", "replace") if p.exists() else ""
    diff = list(difflib.unified_diff(old_text.splitlines(), new_text.splitlines(), "this version", "now", lineterm="", n=2))
    return {"changes": describe_changes(_read_doc(f, fmt_of(p)), _read_doc(p, fmt_of(p)), limit=30),
            "diff": "\n".join(diff[:600]) + ("\n…" if len(diff) > 600 else ""), "same": not diff}


def list_backups(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    out = []
    for b in sorted(backup_dir_for(p).glob(f"*{p.suffix}"), reverse=True):
        stem = b.stem
        stamp, _, label = stem.partition("_")
        try:
            when = datetime.strptime(stamp, "%Y%m%d-%H%M%S-%f").isoformat(timespec="seconds")
        except ValueError:
            when = stamp
        out.append({"id": b.name, "time": when, "label": label.replace("-", " "), "path": str(b)})
    return out


def restore_backup(path: str | Path, backup_id: str | None = None) -> str:
    """Restore the newest backup (or ``backup_id``). The current version is backed up first,
    so a restore can itself be undone."""
    p = Path(path)
    backups = list_backups(p)
    if not backups:
        raise DocumentError(f"no backups for {p}")
    if backup_id:
        chosen = next((b for b in backups if b["id"] == backup_id), None)
    else:  # "undo": the newest real edit, skipping the safety copies restores make of themselves
        chosen = next((b for b in backups if "before restore" not in b["label"]), None)
    if chosen is None:
        raise DocumentError(f"backup '{backup_id}' not found" if backup_id else f"nothing to undo for {p}")
    return restore_version(p, chosen["id"], pop=not backup_id)["restored"]


def restore_version(path: str | Path, backup_id: str, pop: bool = False) -> dict[str, Any]:
    """Restore the saved version ``backup_id``. The current version is backed up first (labelled "before
    restore"), so restoring can itself be undone by restoring that one. ``pop``: remove the restored backup
    (``edge backups --restore`` and the MCP undo walk back in time that way).
    → {"restored": id, "before": id of the backup of the version that was replaced (or None), "fingerprint"}"""
    p = Path(path)
    chosen = next((b for b in list_backups(p) if b["id"] == backup_id), None)
    if chosen is None:
        raise DocumentError(f"backup '{backup_id}' not found")
    src = Path(chosen["path"])
    content = src.read_bytes()
    old_doc = _read_doc(p, fmt_of(p)) if p.exists() else None
    before = _make_backup(p, "before-restore").name if p.exists() else None
    atomic_write(p, content)
    sha = hashlib.sha256(content).hexdigest()
    try:
        summary = describe_changes(old_doc, loads(content.decode("utf-8-sig"), fmt_of(p), str(p)))
    except (DocumentError, UnicodeDecodeError):
        summary = None
    _record_version(p, sha, "restored", summary, restored_from=datetime.fromtimestamp(src.stat().st_mtime)
                    .isoformat(timespec="seconds"))
    if pop:
        src.unlink()  # popping the newest backup makes repeated undo walk back in time
    return {"restored": chosen["id"], "before": before, "fingerprint": sha}


# ---------------------------------------------------------------------- bundles
FILE_PROP_TYPES = {"file"}


def _html_assets(page: str, base_dir: Path) -> set[str]:
    """Local files (images, css, js) referenced by an HTML page, relative to the experiment folder."""
    p = base_dir / page
    if not p.exists():
        return set()
    found = set()
    for ref in re.findall(r"""(?:src|href)\s*=\s*["']([^"'#?]+)""", p.read_text(encoding="utf-8", errors="ignore")):
        if re.match(r"^(?:[a-z]+:|//|/)", ref):
            continue
        target = (p.parent / ref).resolve()
        if target.is_file() and base_dir.resolve() in target.parents:
            found.add(str(target.relative_to(base_dir.resolve()).as_posix()))
    return found


def referenced_files(doc: dict[str, Any], base_dir: Path | None = None) -> set[str]:
    """Relative paths of files an experiment depends on (conditions, images, sounds, HTML pages and
    the assets those pages use)."""
    from .components import component_registry

    reg = component_registry()
    out: set[str] = set()

    def literal(v: Any) -> bool:
        return isinstance(v, str) and v and not v.startswith("$") and not re.match(r"^[a-z]+://", v)

    for r in (doc.get("routines") or {}).values():
        for c in (r or {}).get("components", []) or []:
            cls = reg.get(c.get("type"))
            if cls is None:
                continue
            for k, meta in cls.all_props().items():
                if meta.get("type") in FILE_PROP_TYPES and literal(c.get(k)) and not _is_number(c.get(k)):
                    out.add(_in_media_folder(base_dir, c[k]))
            if c.get("type") == "survey":       # images / media / drill-down files used by survey questions
                try:
                    from .survey import media_files
                    out |= {f for f in media_files(c.get("questions") or []) if literal(f)}
                except Exception:
                    pass
                out |= {q["file"] for q in c.get("questions") or [] if isinstance(q, dict) and literal(q.get("file"))}

    win = (doc.get("settings") or {}).get("window") or {}       # the monitor's gamma calibration file
    if isinstance(win, dict):
        for cal in (win.get("gamma"), (win.get("monitor") or {}).get("calibration") if isinstance(win.get("monitor"), dict) else None):
            if literal(cal) and not _is_number(cal):
                out.add(cal)

    def walk(nodes: Any) -> Iterator[dict]:
        for n in nodes or []:
            if isinstance(n, dict):
                yield n
                yield from walk(n.get("children"))
                yield from walk(n.get("then"))
                yield from walk(n.get("else"))
                for st in (n.get("states") or {}).values():
                    if isinstance(st, dict):
                        yield from walk(st.get("run"))

    html_pages = [f for f in out if f.lower().endswith((".html", ".htm"))]
    out |= {a for page in html_pages for a in _html_assets(page, base_dir)} if base_dir else set()

    for n in walk(doc.get("flow")):
        cond = n.get("conditions")
        if isinstance(cond, dict):
            cond = cond.get("file")
        if literal(cond):
            out.add(cond)
        # pictures, sounds and pages named in a trial list ($column) are part of the experiment too
        if base_dir is not None and n.get("conditions") is not None and not (isinstance(n.get("conditions"), str)
                                                                              and n["conditions"].startswith("$")):
            try:
                from .conditions import load_conditions
                rows = load_conditions(n["conditions"], Path(base_dir))
            except Exception:
                rows = []
            for row in rows:
                for v in row.values():
                    if literal(v) and "." in v and len(v) < 260 and not _is_number(v):
                        v = _in_media_folder(base_dir, v)
                        fp = Path(base_dir) / v
                        try:
                            if fp.is_file() and Path(base_dir).resolve() in fp.resolve().parents:
                                out.add(v)
                        except OSError:
                            continue
    return out


def _in_media_folder(base_dir: Path | None, name: str) -> str:
    """A bare picture/sound/video name the runtime finds in images/, sounds/ or videos/: that file's relative path."""
    if base_dir is None:
        return name
    from .mediapaths import find_media
    p, cands = find_media(base_dir, name)
    return cands[0] if len(cands) == 1 and p == Path(base_dir) / cands[0] else name


def _is_number(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def export_bundle(path: str | Path, out: str | Path | None = None) -> dict[str, Any]:
    """Pack the experiment + referenced files into a ``.edgez`` zip. Missing files are reported."""
    loaded = load_document(path)
    base = loaded.path.parent
    if out:      # a folder (existing, or written with a trailing /) gets <name>.edgez; a new folder is made
        folder = str(out).endswith(("/", "\\")) or Path(out).is_dir()
        out = Path(out) / f"{loaded.path.stem}.edgez" if folder else Path(out)
        if not out.suffix:
            out = out.with_suffix(".edgez")
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        out = loaded.path.with_suffix(".edgez")
    files = sorted(referenced_files(loaded.doc, base))
    included, missing = [], []
    text = None
    if fmt_of(loaded.path) == "yaml" and not loaded.migrations:      # the file as written, comments and all
        try:
            text = loaded.path.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            text = None
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("experiment.yaml", text if text is not None else dumps(loaded.doc))
        manifest = {"edge_format": FORMAT_VERSION, "name": loaded.doc.get("name"), "source": loaded.path.name,
                    "created": datetime.now().isoformat(timespec="seconds"), "files": []}
        for rel in files:
            fp = (base / rel)
            if fp.is_file() and base.resolve() in fp.resolve().parents:
                z.write(fp, f"files/{Path(rel).as_posix()}")
                included.append(rel)
            else:
                missing.append(rel)
        manifest["files"] = included
        try:   # versions and fingerprints, so the receiver can check they run the same thing
            from .reproduce import environment, file_hashes, lock_path
            manifest["environment"] = environment()
            manifest["sha256"] = {k: v for k, v in file_hashes(loaded.doc, base).items() if v}
            lp = lock_path(loaded.path)
            if lp.exists():
                z.write(lp, lp.name)
                manifest["lock"] = lp.name
        except Exception:
            pass
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return {"bundle": str(out), "files": included, "missing": missing}


def import_bundle(bundle: str | Path, dest_dir: str | Path, overwrite: bool = False) -> Path:
    """Unpack a ``.edgez`` bundle into ``dest_dir``; returns the experiment path.

    Everything is checked before anything is written: a bundle with an entry that would land outside
    ``dest_dir`` is refused as a whole, and so is unpacking over files in ``dest_dir`` that differ from the
    bundle's (an edited trial list, another experiment's files). With ``overwrite`` those files are replaced,
    each one backed up first (``edge backups FILE``)."""
    from .reproduce import lock_path
    dest = Path(dest_dir)
    root = dest.resolve()
    writes: list[tuple[Path, bytes]] = []
    with zipfile.ZipFile(bundle) as z:
        manifest = json.loads(z.read("manifest.json"))
        name = Path(manifest.get("source") or "experiment.yaml").name
        if Path(name).suffix.lower() not in (".yaml", ".yml", ".json"):
            name = "experiment.yaml"
        for info in z.infolist():
            if not info.filename.startswith("files/") or info.is_dir():
                continue
            rel = info.filename[len("files/"):]
            if root not in (dest / rel).resolve().parents:
                raise DocumentError(f"{Path(bundle).name} is not a safe bundle: its file '{rel}' would be written "
                                    f"outside {dest}. Nothing was unpacked.")
            writes.append((dest / rel, z.read(info)))
        text = z.read("experiment.yaml").decode("utf-8-sig")
        lock_data = z.read(manifest["lock"]) if manifest.get("lock") in z.namelist() else None
    doc = loads(text, "yaml", str(bundle))
    exp_path = dest / name
    if fmt_of(exp_path) == "yaml" and not migrate(copy.deepcopy(doc)):
        content = text.encode("utf-8")           # exactly as the sender wrote it, comments and all
    else:
        migrate(doc)
        content = dumps({"edge_format": FORMAT_VERSION, **{k: v for k, v in doc.items() if k != "edge_format"}},
                        fmt_of(exp_path)).encode("utf-8")
    writes.append((exp_path, content))
    if lock_data is not None:      # keep the lock, so 'edge verify' works on the receiving computer
        writes.append((lock_path(exp_path), lock_data))
    differ = [t for t, data in writes if t.exists() and (not t.is_file() or t.read_bytes() != data)]
    if differ and not overwrite:
        other = dest.with_name(dest.name + "_2")
        n = 3
        while other.exists():
            other, n = dest.with_name(f"{dest.name}_{n}"), n + 1
        shown = sorted({t.relative_to(dest).as_posix() for t in differ})
        raise DocumentError(f"the folder {dest.name or dest} already has {', '.join(shown[:6])}"
                            f"{' …' if len(shown) > 6 else ''}, different from the bundle's "
                            f"{'copy' if len(shown) == 1 else 'copies'}. Nothing was unpacked, so nothing of yours was "
                            f"replaced: unpack into a new folder instead (e.g. {other.name}), or move those files "
                            "away first.")
    for t, data in writes:
        if t.is_file():
            if t.read_bytes() == data:
                continue
            _make_backup(t, "before unbundle")
        atomic_write(t, data)
    return exp_path
