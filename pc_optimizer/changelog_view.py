"""Visible Changelog tab for PC Optimizer."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import ttk

from . import store


def changelog_candidates() -> list[Path]:
    """Return candidate changelog paths ordered by freshness preference."""
    pkg_dir = Path(__file__).resolve().parent
    return [
        store.DATA_DIR / "changelog.md",
        pkg_dir.parent / "CHANGELOG.md",
        pkg_dir / "CHANGELOG.md",
    ]


def load_changelog_text() -> tuple[str, Path | None]:
    """Load the newest existing PC Optimizer changelog file."""
    existing = [p for p in changelog_candidates() if p.is_file()]
    if not existing:
        return ("No PC Optimizer changelog entries have been recorded yet.", None)
    newest = max(existing, key=lambda p: p.stat().st_mtime)
    try:
        return (newest.read_text(encoding="utf-8", errors="replace"), newest)
    except OSError as exc:
        return (f"Could not read changelog ({newest}): {exc}", newest)


class ChangelogView(ttk.Frame):
    """Read only scrollable view of PC Optimizer's performance changelog."""

    def __init__(self, master):
        super().__init__(master, padding=8)
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        self.source_var = tk.StringVar(value="Changelog")
        ttk.Label(top, textvariable=self.source_var).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body,
            wrap="word",
            bg="#11161d",
            fg="#e5edf5",
            insertbackground="#e5edf5",
            relief="flat",
            font=("Consolas", 10),
            padx=10,
            pady=8,
        )
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.refresh()

    def refresh(self) -> None:
        content, path = load_changelog_text()
        self.source_var.set(f"Changelog: {path}" if path else "Changelog")
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")
