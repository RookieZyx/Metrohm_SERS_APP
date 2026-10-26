"""Share / export zips (milestone 5): contents, raw files untouched, errors."""
from __future__ import annotations

import hashlib
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from api_client import Rig, idle, wait_for
from sers import export


def _make_set(data: Path, folder: str, files: dict[str, bytes]) -> Path:
    p = data / folder
    p.mkdir(parents=True)
    for name, content in files.items():
        (p / name).write_bytes(content)
    return p


def _digests(folder: Path) -> dict[str, str]:
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in folder.iterdir()}


FILES = {"meta.json": b'{"name": "a"}', "rep1.json": b"{}", "result.csv": b"wavenumber,mean\n400,1\n"}


def test_zip_set_contents_and_raw_files_unchanged(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "exports"
    src = _make_set(data, "20261026_120000_a", FILES)
    before = _digests(src)
    path = export.zip_set("20261026_120000_a", data, out)
    assert path == out / "20261026_120000_a.zip"
    with zipfile.ZipFile(path) as zf:
        assert sorted(zf.namelist()) == sorted(f"20261026_120000_a/{n}" for n in FILES)
        for n, content in FILES.items():
            assert zf.read(f"20261026_120000_a/{n}") == content
    assert _digests(src) == before


def test_zip_set_rejects_bad_names(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "exports"
    _make_set(data, "20261026_120000_a", FILES)
    with pytest.raises(ValueError):
        export.zip_set("../data", data, out)
    with pytest.raises(FileNotFoundError):
        export.zip_set("20261026_120000_missing", data, out)


def test_new_export_removes_old_zips_only(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "exports"
    _make_set(data, "20261026_120000_a", FILES)
    _make_set(data, "20261026_130000_b", FILES)
    out.mkdir()
    (out / "keep.txt").write_text("not a zip")
    first = export.zip_set("20261026_120000_a", data, out)
    second = export.zip_set("20261026_130000_b", data, out)
    assert not first.exists() and second.exists()
    assert (out / "keep.txt").exists()


def test_zip_all_has_every_set_and_presets(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "exports"
    _make_set(data, "20261026_120000_a", FILES)
    _make_set(data, "20261026_130000_b", FILES)
    (data / "not_a_set").mkdir()
    presets = tmp_path / "presets.json"
    presets.write_text('{"presets": []}')
    path, n = export.zip_all(data, out, presets, now=datetime(2026, 10, 26, 21, 0, 0))
    assert n == 2 and path.name == "SERS_App_export_20261026_210000.zip"
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
    assert "presets.json" in names
    assert {f"data/20261026_120000_a/{f}" for f in FILES} <= names
    assert {f"data/20261026_130000_b/{f}" for f in FILES} <= names
    assert not any("not_a_set" in n for n in names)


# ------------------------------------------------------------------ API routes

def test_export_routes(tmp_path: Path) -> None:
    rig = Rig(tmp_path, data_dir=tmp_path / "data")
    try:
        c = rig.client
        wait_for(c, idle)
        assert c.post("/api/export").status_code == 404  # nothing saved yet
        assert c.post("/api/start", json={"name": "s1"}).status_code == 200
        assert c.post("/api/export").status_code == 409  # measuring
        wait_for(c, lambda s: idle(s) and s["current"]["status"] != "running", timeout=20)
        folder = c.get("/api/history").json()[0]["folder"]

        r = c.post(f"/api/sets/{folder}/export")
        assert r.status_code == 200
        body = r.json()
        assert body["name"] == f"{folder}.zip" and Path(body["path"]).is_file()
        assert Path(body["path"]).parent == tmp_path / "exports"  # next to data/
        with zipfile.ZipFile(body["path"]) as zf:
            assert f"{folder}/rep1.json" in zf.namelist()

        assert c.post("/api/sets/20261026_120000_nope/export").status_code == 404
        assert c.post("/api/sets/..%2Fdata/export").status_code == 404

        r = c.post("/api/export")
        assert r.status_code == 200 and r.json()["sets"] == 1
    finally:
        rig.close()
