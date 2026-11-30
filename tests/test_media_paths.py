"""Bare picture / sound names resolve against the experiment's media folders (U-10).

The builder copies an uploaded picture into images/ but shows it as "face_sad.png"; a trial-list cell that says just
that must work at run time, in validation and in a bundle. A name found in two folders is reported, not guessed, and
empty cells of a column that feeds a picture are flagged.
"""
import struct
import zlib
from pathlib import Path

from edge.mediapaths import find_media, media_candidates, media_path
from edge.model import Experiment


def _png(path: Path, w: int = 1, h: int = 1) -> None:
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _doc(cells, comp=None):
    comp = comp or {"id": "pic", "type": "image", "image": "$picture"}
    return {"name": "faces", "routines": {"trial": {"duration": 0.5, "components": [comp]}},
            "flow": [{"loop": "trials", "conditions": [{"picture": c} for c in cells], "children": ["trial"]}]}


def _problems(doc, base):
    return [str(i) for i in Experiment.from_dict(doc, base_dir=base).validate() if i.level != "info"]


def test_a_bare_name_resolves_to_the_one_media_folder_that_has_it(tmp_path):
    _png(tmp_path / "images" / "face_sad.png")
    assert media_candidates(tmp_path, "face_sad.png") == ["images/face_sad.png"]
    assert media_path(tmp_path, "face_sad.png") == tmp_path / "images" / "face_sad.png"
    # a file next to the experiment wins; a name with a folder is never redirected
    _png(tmp_path / "face_sad.png")
    assert media_path(tmp_path, "face_sad.png") == tmp_path / "face_sad.png"
    assert media_path(tmp_path, "other/face_sad.png") == tmp_path / "other" / "face_sad.png"
    assert media_candidates(tmp_path, "other/face_sad.png") == []
    # nowhere: the plain path (which doesn't exist), so errors still name what was written
    assert find_media(tmp_path, "nope.png") == (tmp_path / "nope.png", [])


def test_validation_accepts_bare_names_of_uploaded_pictures(tmp_path):
    _png(tmp_path / "images" / "face_sad.png")
    _png(tmp_path / "images" / "face_happy.png")
    assert _problems(_doc(["face_sad.png", "face_happy.png"]), tmp_path) == []
    # a picture chosen directly (not from a column) too
    assert _problems(_doc([], {"id": "pic", "type": "image", "image": "face_sad.png", "duration": 1})
                     | {"flow": ["trial"]}, tmp_path) == []


def test_a_name_in_two_folders_is_reported_not_guessed(tmp_path):
    _png(tmp_path / "images" / "face_sad.png")
    _png(tmp_path / "videos" / "face_sad.png")
    m = _problems(_doc(["face_sad.png"]), tmp_path)
    assert len(m) == 1 and "'face_sad.png' is in more than one folder (images/face_sad.png, videos/face_sad.png)" in m[0]
    assert "write the folder too, e.g. images/face_sad.png" in m[0]
    assert media_path(tmp_path, "face_sad.png") == tmp_path / "face_sad.png"      # the runtime doesn't pick one either


def test_a_misspelt_bare_name_suggests_the_file_in_its_media_folder(tmp_path):
    _png(tmp_path / "images" / "face_sad.png")
    m = _problems(_doc(["face_sda.png"]), tmp_path)
    assert len(m) == 1 and "not found: face_sda.png" in m[0] and "did you mean images/face_sad.png?" in m[0]


def test_empty_cells_of_a_picture_column_are_flagged(tmp_path):
    _png(tmp_path / "images" / "face_sad.png")
    m = _problems(_doc(["face_sad.png", "", "face_sad.png", None]), tmp_path)
    assert len(m) == 1 and "2 of 4 rows of trial-list column 'picture' are empty: on those trials there is no picture to show" in m[0]
    # a picture shown only on some trials may leave the other rows empty
    comp = {"id": "pic", "type": "image", "image": "$picture", "if": "$picture != ''"}
    assert _problems(_doc(["face_sad.png", ""], comp), tmp_path) == []


def test_empty_cells_of_a_sound_column_are_flagged(tmp_path):
    (tmp_path / "sounds").mkdir()
    (tmp_path / "sounds" / "beep.wav").write_bytes(b"RIFF")
    m = _problems(_doc(["beep.wav", ""], {"id": "s", "type": "sound", "sound": "$picture"}), tmp_path)
    assert len(m) == 1 and "1 of 2 rows of trial-list column 'picture' is empty: on those trials there is no sound to play" in m[0]


def test_the_run_shows_a_picture_named_by_its_bare_name(tmp_path):
    from conftest import run_headless
    _png(tmp_path / "images" / "face_sad.png", 40, 30)
    summary, session, be = run_headless(_doc(["face_sad.png"]), tmp_path)
    assert not summary.get("errors")
    stim = be.make_image(image="face_sad.png", size=None, pos=(0, 0))
    assert stim.native_size() == (40, 30)


def test_a_bundle_carries_pictures_named_by_their_bare_name(tmp_path):
    from edge.storage import referenced_files
    _png(tmp_path / "images" / "face_sad.png")
    _png(tmp_path / "images" / "face_happy.png")
    doc = _doc(["face_sad.png"])
    doc["routines"]["trial"]["components"].append({"id": "p2", "type": "image", "image": "face_happy.png", "duration": 1})
    refs = referenced_files(doc, tmp_path)
    assert {"images/face_sad.png", "images/face_happy.png"} <= refs


def test_the_builder_preview_finds_a_picture_by_its_bare_name(tmp_path):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from edge.builder.server import BuilderApp, make_handler
    root = tmp_path / "root"
    _png(root / "s" / "images" / "face_sad.png")
    (root / "s" / "exp.yaml").write_text("name: e\nroutines:\n  a:\n    components:\n      - {id: t, type: text, text: hi, duration: 0.1}\nflow: [a]\n")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(BuilderApp(root)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/file?path=s/face_sad.png") as r:
            assert r.status == 200 and r.read() == (root / "s" / "images" / "face_sad.png").read_bytes()
        try:
            urllib.request.urlopen(base + "/api/file?path=s/nope.png")
            raise AssertionError("expected a 404")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        httpd.shutdown()
