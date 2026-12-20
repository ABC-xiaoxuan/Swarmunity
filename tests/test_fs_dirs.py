"""Cross-platform unit tests for `/api/fs/dirs` directory browser helper."""

from __future__ import annotations

from pathlib import Path

from zhongling.daemon import _list_dirs_payload


def test_posix_empty_path_defaults_to_home_instead_of_windows_drives(tmp_path: Path, monkeypatch):
    (tmp_path / "ProjectA").mkdir()
    (tmp_path / "ProjectB").mkdir()
    (tmp_path / ".hidden").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    res = _list_dirs_payload("", recent=[], is_windows=False)
    assert res["current"] == str(tmp_path)
    assert res["home"] == str(tmp_path)
    names = [Path(e).name for e in res["entries"]]
    assert "ProjectA" in names and "ProjectB" in names
    assert ".hidden" not in names


def test_missing_leaf_path_falls_back_to_nearest_existing_parent(tmp_path: Path):
    sub = tmp_path / "existing"
    sub.mkdir()
    (sub / "child").mkdir()

    res = _list_dirs_payload(str(sub / "not_created_yet" / "deep"), recent=[], is_windows=False)
    assert res["current"] == str(sub)
    assert any(Path(e).name == "child" for e in res["entries"])
