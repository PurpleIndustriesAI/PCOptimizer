"""Tests for the visible PC Optimizer Changelog tab and loader."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path

from pc_optimizer import changelog_view, store


def test_load_changelog_prefers_newest_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    data_log = tmp_path / "changelog.md"
    data_log.write_text("# PC Optimizer Changelog\n\n## 2026-11-19\n* Click through fix\n", encoding="utf-8")

    text, path = changelog_view.load_changelog_text()
    assert path == data_log
    assert "Click through fix" in text


def test_changelog_view_renders_and_refreshes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    data_log = tmp_path / "changelog.md"
    data_log.write_text("# PC Optimizer Changelog\nInitial entry\n", encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        view = changelog_view.ChangelogView(root)
        assert "Initial entry" in view.text.get("1.0", "end")
        data_log.write_text("# PC Optimizer Changelog\nUpdated entry\n", encoding="utf-8")
        view.refresh()
        assert "Updated entry" in view.text.get("1.0", "end")
    finally:
        root.destroy()
