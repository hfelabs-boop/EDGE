"""Where a picture, sound or video named in an experiment is.

A name is relative to the experiment's folder (``images/face_sad.png``). The builder copies uploaded files into
``images/``, ``sounds/`` or ``videos/`` but shows them by their bare name, so a bare name (``face_sad.png``) that is not
next to the experiment is also looked up in those folders. It resolves only when exactly one folder has it:
when several do, the name is ambiguous and stays unresolved (validation reports it).
"""
from __future__ import annotations

from pathlib import Path

#: the folders EDGE puts uploaded media in (builder/server.py ASSET_FOLDERS), in lookup order
MEDIA_FOLDERS = ("images", "sounds", "videos")


def _is_bare(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and not Path(name).is_absolute()


def media_candidates(base: Path | str, name: str) -> list[str]:
    """The relative paths (``images/x.png``) a bare name could mean, in MEDIA_FOLDERS order."""
    if not isinstance(name, str) or not _is_bare(name):
        return []
    base = Path(base)
    out = []
    for d in MEDIA_FOLDERS:
        try:
            if (base / d / name).is_file():
                out.append(f"{d}/{name}")
        except OSError:
            continue
    return out


def find_media(base: Path | str, name: str) -> tuple[Path, list[str]]:
    """(the path to open, the folders' candidates when a bare name was looked up).

    The path is the file next to the experiment when it exists (or the name is absolute or has a folder); otherwise the
    one match in a media folder; with no match or several matches, the plain ``base / name`` (which does not exist)."""
    p = Path(name)
    if p.is_absolute():
        return p, []
    direct = Path(base) / p
    try:
        if direct.exists():
            return direct, []
    except OSError:
        return direct, []
    cands = media_candidates(base, name)
    if len(cands) == 1:
        return Path(base) / cands[0], cands
    return direct, cands


def media_path(base: Path | str, name: str) -> Path:
    """The path to open for a picture/sound/video name (see find_media)."""
    return find_media(base, name)[0]
