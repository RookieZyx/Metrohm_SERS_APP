"""Tests for saving, CSV output, history, loading and renaming sets."""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from sers.measurement import SetResult, run_set
from sers.mira.device import MiraDevice, Params
from sers.mira.simulator import FakeMiraSerial
from sers.storage import list_sets, load_set, rename_set, sanitize_name, save_set, write_csv


def measured(cancel_after: int | None = None) -> SetResult:
    import threading

    dev = MiraDevice(port=FakeMiraSerial(start_delay=0))
    dev.connect()
    cancel = threading.Event()

    def on_event(e: dict) -> None:
        if cancel_after and e["type"] == "spectrum" and e["index"] == cancel_after:
            cancel.set()

    return run_set(dev, Params(), name="4-MBA test", cancel=cancel, on_event=on_event)


# --------------------------------------------------------------------------- sanitising

@pytest.mark.parametrize("raw, clean", [
    ("sample", "sample"),
    ("4-MBA test", "4-MBA_test"),
    ("  a/b\\c:d*e?  ", "a_b_c_d_e"),
    ("../../etc", "etc"),
    ("µg/mL 10", "g_mL_10"),
    ("", "sample"),
    ("!!!", "sample"),
    ("x" * 100, "x" * 60),
])
def test_sanitize_name(raw: str, clean: str) -> None:
    assert sanitize_name(raw) == clean


# --------------------------------------------------------------------------- csv

def test_write_csv_full_and_partial(tmp_path: Path) -> None:
    x = np.array([400.0, 401.0])
    reps = [np.array([1.0, 2.0]), np.array([3.0, 4.0]), np.array([5.0, 6.0])]
    write_csv(tmp_path / "a.csv", x, reps, np.array([3.0, 4.0]), np.array([2.0, 2.0]))
    rows = list(csv.reader((tmp_path / "a.csv").open()))
    assert rows[0] == ["wavenumber", "rep1", "rep2", "rep3", "mean", "sd"]
    assert rows[1] == ["400", "1", "3", "5", "3", "2"]

    write_csv(tmp_path / "b.csv", x, reps[:1], None, None)
    assert list(csv.reader((tmp_path / "b.csv").open()))[0] == ["wavenumber", "rep1"]


# --------------------------------------------------------------------------- save/load

def test_save_complete_set(tmp_path: Path) -> None:
    res = measured()
    path = save_set(res, tmp_path, "192600200802531", "8.0.118")
    assert path.name.endswith("_4-MBA_test")
    assert path.name[:15] == res.started.strftime("%Y%m%d_%H%M%S")
    for i, spec in enumerate(res.spectra, 1):
        assert (path / f"rep{i}.json").read_bytes() == spec.raw  # unmodified
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "complete"
    assert meta["params"] == {"laser_power": 3, "int_time": 1.0, "averages": 1, "raster": True,
                              "pause_s": 0.0}
    assert meta["scan_numbers"] == [s.scan_number for s in res.spectra]
    assert meta["device"] == {"serial": "192600200802531", "firmware": "8.0.118",
                              "simulated": False}
    assert len(meta["durations"]["per_scan_s"]) == 3

    with (path / "result.csv").open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["wavenumber", "rep1", "rep2", "rep3", "mean", "sd"]
    assert len(rows) == 1 + 1901
    data = np.array(rows[1:], dtype=float)
    np.testing.assert_allclose(data[:, 4], data[:, 1:4].mean(axis=1), rtol=1e-9)
    np.testing.assert_allclose(data[:, 5], data[:, 1:4].std(axis=1, ddof=1), rtol=1e-6)

    loaded = load_set(path.name, tmp_path)
    assert len(loaded["reps"]) == 3 and len(loaded["x"]) == 1901
    assert loaded["mean"] is not None and loaded["sd"] is not None


def test_save_cancelled_partial_set(tmp_path: Path) -> None:
    res = measured(cancel_after=1)
    path = save_set(res, tmp_path)
    assert sorted(p.name for p in path.iterdir()) == ["meta.json", "rep1.json", "result.csv"]
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "cancelled" and meta["n_completed"] == 1
    loaded = load_set(path.name, tmp_path)
    assert loaded["mean"] is None and len(loaded["reps"]) == 1


def test_save_same_second_does_not_overwrite(tmp_path: Path) -> None:
    res = measured()
    a = save_set(res, tmp_path)
    b = save_set(res, tmp_path)
    assert a != b and a.exists() and b.exists()


def test_history_newest_first(tmp_path: Path) -> None:
    res = measured()
    for ts, name in [("20261025_100000", "old"), ("20261025_120000", "new"),
                     ("20261025_110000", "mid")]:
        res.started = datetime.strptime(ts, "%Y%m%d_%H%M%S")
        res.name = name
        save_set(res, tmp_path)
    (tmp_path / "not_a_set").mkdir()
    assert [m["name"] for m in list_sets(tmp_path)] == ["new", "mid", "old"]
    assert list_sets(tmp_path / "missing") == []


# --------------------------------------------------------------------------- rename

def test_rename_keeps_prefix_and_updates_meta(tmp_path: Path) -> None:
    path = save_set(measured(), tmp_path)
    new = rename_set(path.name, "chip 7 / 10 µM", tmp_path)
    assert new == path.name[:15] + "_chip_7_10_M"
    assert not path.exists() and (tmp_path / new).is_dir()
    meta = json.loads((tmp_path / new / "meta.json").read_text(encoding="utf-8"))
    assert meta["name"] == "chip_7_10_M" and meta["folder"] == new
    assert [m["folder"] for m in list_sets(tmp_path)] == [new]


def test_rename_to_same_name_is_noop(tmp_path: Path) -> None:
    path = save_set(measured(), tmp_path)
    assert rename_set(path.name, "4-MBA test", tmp_path) == path.name


def test_rename_collision(tmp_path: Path) -> None:
    res = measured()
    a = save_set(res, tmp_path)
    res.name = "other"
    save_set(res, tmp_path)
    with pytest.raises(FileExistsError):
        rename_set(a.name, "other", tmp_path)
    assert a.exists()


@pytest.mark.parametrize("folder", ["..", "../x", "20261025_100000_x/../..", "foo", ""])
def test_rename_rejects_bad_folder(tmp_path: Path, folder: str) -> None:
    with pytest.raises((ValueError, FileNotFoundError)):
        rename_set(folder, "x", tmp_path)


def test_rename_missing_set(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        rename_set("20261025_100000_nothere", "x", tmp_path)


def test_delete_moves_set_to_trash(tmp_path: Path) -> None:
    from sers.storage import delete_set, list_sets

    data = tmp_path / "data"
    for stamp in ("20261026_120000", "20261026_130000"):
        p = data / f"{stamp}_a"
        p.mkdir(parents=True)
        (p / "meta.json").write_text('{"name": "a"}', encoding="utf-8")
        (p / "rep1.json").write_bytes(b"raw")
    target = delete_set("20261026_120000_a", data)
    assert target == tmp_path / "trash" / "20261026_120000_a"
    assert (target / "rep1.json").read_bytes() == b"raw"  # nothing erased
    assert [m["folder"] for m in list_sets(data)] == ["20261026_130000_a"]
    # same name deleted again gets a suffix instead of overwriting
    (data / "20261026_120000_a").mkdir()
    (data / "20261026_120000_a" / "meta.json").write_text("{}", encoding="utf-8")
    assert delete_set("20261026_120000_a", data).name == "20261026_120000_a~2"
    with pytest.raises(FileNotFoundError):
        delete_set("20261026_120000_a", data)
    with pytest.raises(ValueError):
        delete_set("../data", data)
