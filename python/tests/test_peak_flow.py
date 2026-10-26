"""Presets file, peaks.csv / meta analysis, re-analysis, and analysis after a measured set."""
from __future__ import annotations

import csv
import hashlib
import json
import time
from pathlib import Path

import pytest

from sers.analysis import Preset, Window
from sers.measurement import run_set
from sers.mira.device import MiraDevice, Params
from sers.mira.simulator import FakeMiraSerial, SimBackend
from sers.presets import delete_preset, get_preset, load_presets, save_presets, upsert_preset
from sers.storage import analyse_saved_set, load_set, read_reps, save_set
from sers.worker import Busy, DeviceWorker

P_B = Preset("Analyte B", (Window("1000", 985, 1015), Window("1584", 1560, 1610)))


# --------------------------------------------------------------------------- presets file

def test_first_load_creates_builtin(tmp_path: Path) -> None:
    path = tmp_path / "presets.json"
    presets = load_presets(path)
    assert [p.name for p in presets] == ["4-MBA"]
    assert path.is_file()


def test_upsert_add_replace_rename_delete(tmp_path: Path) -> None:
    path = tmp_path / "presets.json"
    upsert_preset(P_B, path)
    assert [p.name for p in load_presets(path)] == ["4-MBA", "Analyte B"]
    changed = Preset("Analyte B", (Window("1001", 980, 1020),))
    with pytest.raises(ValueError, match="already exists"):
        upsert_preset(changed, path)  # creating never overwrites
    upsert_preset(changed, path, old_name="Analyte B")
    assert get_preset("analyte b", path) == changed  # case-insensitive lookup
    renamed = Preset("Analyte C", changed.windows)
    upsert_preset(renamed, path, old_name="Analyte B")
    assert [p.name for p in load_presets(path)] == ["4-MBA", "Analyte C"]  # order kept
    delete_preset("analyte c", path)
    assert [p.name for p in load_presets(path)] == ["4-MBA"]
    with pytest.raises(KeyError):
        delete_preset("nope", path)
    with pytest.raises(KeyError):
        get_preset("nope", path)
    with pytest.raises(KeyError):
        upsert_preset(P_B, path, old_name="nope")


def test_name_clash_refused(tmp_path: Path) -> None:
    path = tmp_path / "presets.json"
    upsert_preset(P_B, path)
    with pytest.raises(ValueError, match="already exists"):
        upsert_preset(Preset("4-mba", P_B.windows), path, old_name="Analyte B")
    with pytest.raises(ValueError):
        save_presets([P_B, Preset("analyte B", P_B.windows)], path)


def test_invalid_entries_skipped(tmp_path: Path) -> None:
    path = tmp_path / "presets.json"
    path.write_text(json.dumps({"presets": [
        {"name": "ok", "windows": [{"label": "a", "lo": 1000, "hi": 1030}]},
        {"name": "bad", "windows": [{"label": "a", "lo": 1030, "hi": 1000}]},
        {"windows": []},
    ]}), encoding="utf-8")
    assert [p.name for p in load_presets(path)] == ["ok"]


# --------------------------------------------------------------------------- saving & re-analysis

def saved_set(tmp_path: Path, cancel_after: int | None = None) -> Path:
    import threading

    dev = MiraDevice(port=FakeMiraSerial(start_delay=0))
    dev.connect()
    cancel = threading.Event()

    def on(e):
        if cancel_after and e["type"] == "spectrum" and e["index"] == cancel_after:
            cancel.set()

    res = run_set(dev, Params(int_time=2.0), name="peaks", cancel=cancel, on_event=on)
    return save_set(res, tmp_path / "data")


def sha(path: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in path.iterdir() if p.name.startswith("rep") or p.name == "result.csv"}


def test_new_set_meta_has_empty_analysis(tmp_path: Path) -> None:
    path = saved_set(tmp_path)
    assert json.loads((path / "meta.json").read_text(encoding="utf-8"))["analysis"] is None
    assert not (path / "peaks.csv").exists()


def test_analyse_saved_set_writes_peaks_and_meta(tmp_path: Path) -> None:
    path = saved_set(tmp_path)
    raw_before = sha(path)
    a = analyse_saved_set(path.name, get_preset("4-MBA", tmp_path / "p.json"), tmp_path / "data")
    assert sha(path) == raw_before  # raw files never change
    assert a["preset"] == "4-MBA" and a["int_time"] == 2.0 and "analysed" in a
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    assert meta["analysis"]["summary"][0]["label"] == "1077"
    rows = list(csv.reader((path / "peaks.csv").open(encoding="utf-8")))
    assert rows[0] == ["label", "lo", "hi", "rep", "position", "height_counts", "height_cps"]
    assert len(rows) == 1 + 3 * 2
    first = rows[1]
    assert first[0] == "1077" and first[3] == "1"
    assert float(first[6]) == pytest.approx(float(first[5]) / 2.0, rel=1e-3)  # counts / int_time
    assert abs(float(first[4]) - 1077) < 2
    # load_set exposes the analysis through meta
    assert load_set(path.name, tmp_path / "data")["meta"]["analysis"]["preset"] == "4-MBA"


def test_reanalyse_with_other_preset_and_clear(tmp_path: Path) -> None:
    path = saved_set(tmp_path)
    analyse_saved_set(path.name, get_preset("4-MBA", tmp_path / "p.json"), tmp_path / "data")
    a = analyse_saved_set(path.name, P_B, tmp_path / "data")
    assert a["preset"] == "Analyte B"
    assert list(csv.reader((path / "peaks.csv").open()))[1][0] == "1000"
    assert analyse_saved_set(path.name, None, tmp_path / "data") is None
    assert not (path / "peaks.csv").exists()
    assert json.loads((path / "meta.json").read_text(encoding="utf-8"))["analysis"] is None


def test_partial_set_analysis_has_no_sd(tmp_path: Path) -> None:
    path = saved_set(tmp_path, cancel_after=1)
    a = analyse_saved_set(path.name, P_B, tmp_path / "data")
    assert len(a["reps"]) == 1
    assert a["summary"][0]["height_counts"]["sd"] is None


def test_read_reps_matches_result_csv(tmp_path: Path) -> None:
    path = saved_set(tmp_path)
    x, reps = read_reps(path)
    loaded = load_set(path.name, tmp_path / "data")
    assert len(reps) == 3 and len(x) == 1901
    assert reps[0][677] == pytest.approx(loaded["reps"][0][677], rel=1e-9)


# --------------------------------------------------------------------------- worker

@pytest.fixture
def worker(tmp_path: Path):
    w = DeviceWorker(SimBackend(start_delay=0.05), tmp_path / "data", poll_s=0.05,
                     presets_path=tmp_path / "presets.json")
    w.begin()
    deadline = time.monotonic() + 5
    while w.state != "idle":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    yield w
    w.shutdown(timeout=5)


def wait_done(w: DeviceWorker) -> dict:
    deadline = time.monotonic() + 5
    while w.state == "measuring" or (w.current and w.current["status"] == "running"):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return w.current


def test_set_with_preset_is_analysed(worker: DeviceWorker, tmp_path: Path) -> None:
    worker.set_preset("4-mba")
    assert worker.snapshot()["preset"] == "4-MBA"  # canonical name
    worker.start("with preset")
    cur = wait_done(worker)
    assert cur["preset"] == "4-MBA" and cur["analysis_error"] is None
    assert cur["analysis"]["summary"][1]["label"] == "1584"
    assert cur["meta"]["analysis"]["preset"] == "4-MBA"
    assert (tmp_path / "data" / cur["folder"] / "peaks.csv").is_file()


def test_set_without_preset_not_analysed(worker: DeviceWorker, tmp_path: Path) -> None:
    worker.start("no preset")
    cur = wait_done(worker)
    assert cur["analysis"] is None and cur["preset"] is None
    assert not (tmp_path / "data" / cur["folder"] / "peaks.csv").exists()


def test_unknown_preset_refused(worker: DeviceWorker) -> None:
    with pytest.raises(KeyError):
        worker.set_preset("nope")
    worker.set_preset(None)
    assert worker.preset_name is None


def test_preset_change_refused_while_measuring(tmp_path: Path) -> None:
    w = DeviceWorker(SimBackend(start_delay=0.3), tmp_path / "data", poll_s=0.05,
                     presets_path=tmp_path / "presets.json")
    w.begin()
    try:
        deadline = time.monotonic() + 5
        while w.state != "idle":
            assert time.monotonic() < deadline
            time.sleep(0.01)
        w.start("busy")
        with pytest.raises(Busy):
            w.set_preset("4-MBA")
    finally:
        w.shutdown(timeout=5)


def test_preset_deleted_mid_set_still_saves(worker: DeviceWorker, tmp_path: Path) -> None:
    upsert_preset(P_B, tmp_path / "presets.json")
    worker.set_preset("Analyte B")
    delete_preset("Analyte B", tmp_path / "presets.json")
    worker.start("orphan")
    cur = wait_done(worker)
    assert cur["status"] == "complete" and cur["folder"]
    assert "Peak analysis failed" in cur["analysis_error"]
    assert (tmp_path / "data" / cur["folder"] / "result.csv").is_file()
